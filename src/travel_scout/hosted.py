"""The Engine as the hosted jobs build it: real adapters, configured from the
Lambda's environment. The CDK stack (`infra/`) sets every variable below.

- TRAVEL_SCOUT_TABLE: the DynamoDB table
- SEATS_AERO_SECRET_NAME: the Secrets Manager secret holding the seats.aero key
- FIRECRAWL_SECRET_NAME: the same for the Firecrawl key
- TRAVEL_SCOUT_MODEL_ID: the Bedrock model (see `travel_scout.bedrock`)
- TRAVEL_SCOUT_PLANNER_EMAIL, TRAVEL_SCOUT_APP_URL: where alerts go and the
  chat's base URL
- TRAVEL_SCOUT_SENDER_EMAIL: the SES-verified From address (set only on the
  alerts job; other jobs never send)
- TRAVEL_SCOUT_BUDGET_NAME, TRAVEL_SCOUT_BUDGET_ACCOUNT: the AWS Budget the
  spend meter reads (see `travel_scout.aws_spend`)
- TRAVEL_SCOUT_SPEND_CAP_USD: the monthly spend cap (default $25)
- TRAVEL_SCOUT_FIRECRAWL_USD_PER_CREDIT: Firecrawl's price per credit
  (default: a placeholder, see `travel_scout.spend`)
- TRAVEL_SCOUT_BUSY_RULES: the busy jobs' EventBridge rule names (set only on
  the chat and the search picks job, which turn them on and off; see
  `travel_scout.eventbridge`)

Secret values are read at run time, kept in memory only, and never logged.
"""

import os
import time
from datetime import UTC, datetime
from decimal import Decimal

from travel_scout.aws_spend import (
    BUDGET_ACCOUNT_VARIABLE,
    BUDGET_NAME_VARIABLE,
    DEFAULT_BUDGET_NAME,
    SPEND_CAP_VARIABLE,
    USD_PER_CREDIT_VARIABLE,
    BudgetSpend,
    DynamoDbFirecrawlCredits,
)
from travel_scout.bedrock import MODEL_ID_VARIABLE, BedrockModel
from travel_scout.dynamodb import TABLE_VARIABLE, DynamoDbStorage
from travel_scout.engine import MONTHLY_SPEND_CAP_USD, Engine
from travel_scout.eventbridge import BUSY_RULES_VARIABLE, EventBridgeSchedules, rule_names
from travel_scout.firecrawl import (
    FirecrawlCashFares,
    FirecrawlPlaces,
    FirecrawlPositioningPrices,
)
from travel_scout.seats_aero import SeatsAeroAwardSource
from travel_scout.spend import (
    FIRECRAWL_USD_PER_CREDIT_PLACEHOLDER,
    CASH,
    POSITIONING,
    FirecrawlCreditCounter,
    ModelTokenCounter,
    MonthlySpend,
)
from travel_scout.ses import SesMailer

SEATS_AERO_SECRET_VARIABLE = "SEATS_AERO_SECRET_NAME"
FIRECRAWL_SECRET_VARIABLE = "FIRECRAWL_SECRET_NAME"
PLANNER_EMAIL_VARIABLE = "TRAVEL_SCOUT_PLANNER_EMAIL"
APP_URL_VARIABLE = "TRAVEL_SCOUT_APP_URL"
SENDER_EMAIL_VARIABLE = "TRAVEL_SCOUT_SENDER_EMAIL"

SECRET_KEPT_FOR_SECONDS = 300
"""How long a warm Lambda reuses a secret before reading it again, so a
rotated key is picked up within minutes without a read on every search."""


class SecretUnavailable(RuntimeError):
    """A secret couldn't be read. The message names the secret, never its value."""


class SecretValue:
    """Reads one Secrets Manager secret's string when called. The secret holds
    the bare key, not JSON."""

    def __init__(self, secret_name: str, *, client=None, monotonic=time.monotonic):
        self._name = secret_name
        self._client = client
        self._monotonic = monotonic
        self._value: str | None = None
        self._read_at = 0.0

    def __call__(self) -> str:
        now = self._monotonic()
        if self._value is None or now - self._read_at > SECRET_KEPT_FOR_SECONDS:
            self._value = self._read()
            self._read_at = now
        return self._value

    def __repr__(self) -> str:
        return f"SecretValue({self._name!r})"  # never the value

    def _read(self) -> str:
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            response = self._secrets_manager().get_secret_value(SecretId=self._name)
        except ClientError as e:
            code = e.response.get("Error", {}).get("Code", "unknown error")
            raise SecretUnavailable(f"Couldn't read secret {self._name} ({code}).") from None
        except BotoCoreError as e:
            raise SecretUnavailable(
                f"Couldn't read secret {self._name} ({type(e).__name__})."
            ) from None
        value = (response.get("SecretString") or "").strip()
        if not value:
            raise SecretUnavailable(f"Secret {self._name} has no string value.")
        return value

    def _secrets_manager(self):
        if self._client is None:
            import boto3

            self._client = boto3.client("secretsmanager")
        return self._client


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)




def hosted_engine(environ=os.environ) -> Engine:
    """The Engine with its hosted adapters. Nothing is called until it runs."""
    return hosted_jobs(environ)[0]


def hosted_jobs(
    environ=os.environ,
) -> tuple[Engine, FirecrawlCreditCounter, ModelTokenCounter]:
    """The hosted Engine and the counters of the Firecrawl credits it spends
    and the model tokens it uses, which the scheduled jobs report in their
    summaries."""
    tokens = ModelTokenCounter()
    model = BedrockModel(model_id=environ.get(MODEL_ID_VARIABLE), on_usage=tokens.used)
    clock = SystemClock()
    table = environ[TABLE_VARIABLE]
    credits = DynamoDbFirecrawlCredits(table_name=table)
    counter = FirecrawlCreditCounter(credits, clock)
    engine = Engine(
        award_source=SeatsAeroAwardSource(
            api_key=SecretValue(environ[SEATS_AERO_SECRET_VARIABLE])
        ),
        positioning_prices=FirecrawlPositioningPrices(
            api_key=SecretValue(environ[FIRECRAWL_SECRET_VARIABLE]),
            model=model,
            on_credits=counter.for_use(POSITIONING),
        ),
        model=model,
        # With no sender configured, a send raises, so no alert history is
        # saved as if an email went out.
        mailer=SesMailer(sender=environ.get(SENDER_EMAIL_VARIABLE, "")),
        clock=clock,
        storage=DynamoDbStorage(table_name=table),
        spend_meter=MonthlySpend(
            aws_spend=BudgetSpend(
                budget_name=environ.get(BUDGET_NAME_VARIABLE) or DEFAULT_BUDGET_NAME,
                account_id=environ.get(BUDGET_ACCOUNT_VARIABLE) or None,
            ),
            credits=credits,
            usd_per_credit=_decimal(
                environ, USD_PER_CREDIT_VARIABLE, FIRECRAWL_USD_PER_CREDIT_PLACEHOLDER
            ),
            clock=clock,
        ),
        planner_email=environ.get(PLANNER_EMAIL_VARIABLE, ""),
        app_url=environ.get(APP_URL_VARIABLE, ""),
        spend_cap_usd=_decimal(environ, SPEND_CAP_VARIABLE, MONTHLY_SPEND_CAP_USD),
        schedules=EventBridgeSchedules(rule_names(environ.get(BUSY_RULES_VARIABLE))),
        # City lookups serve Cash Briefs, so their credits count as cash.
        places=FirecrawlPlaces(
            api_key=SecretValue(environ[FIRECRAWL_SECRET_VARIABLE]),
            on_credits=counter.for_use(CASH),
        ),
        cash_fares=FirecrawlCashFares(
            api_key=SecretValue(environ[FIRECRAWL_SECRET_VARIABLE]),
            on_credits=counter.for_use(CASH),
        ),
        firecrawl_credits=credits,
    )
    return engine, counter, tokens


def _decimal(environ, name: str, default: Decimal) -> Decimal:
    value = environ.get(name)
    return default if not value else Decimal(value)
