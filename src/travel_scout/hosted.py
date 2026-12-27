"""The Engine as the hosted jobs build it: real adapters, configured from the
Lambda's environment. The CDK stack (`infra/`) sets every variable below.

- TRAVEL_SCOUT_TABLE: the DynamoDB table
- SEATS_AERO_SECRET_NAME: the Secrets Manager secret holding the seats.aero key
- FIRECRAWL_SECRET_NAME: the same for the Firecrawl key (no adapter uses it yet)
- TRAVEL_SCOUT_MODEL_ID: the Bedrock model (see `travel_scout.bedrock`)
- TRAVEL_SCOUT_PLANNER_EMAIL, TRAVEL_SCOUT_APP_URL: where alerts go and the
  chat's base URL (alerts aren't sent from AWS yet)

Secret values are read at run time, kept in memory only, and never logged.
"""

import os
import time
from datetime import UTC, datetime
from decimal import Decimal

from travel_scout.bedrock import BedrockModel
from travel_scout.dynamodb import DynamoDbStorage
from travel_scout.engine import Engine
from travel_scout.ports import Email, Price
from travel_scout.seats_aero import SeatsAeroAwardSource

SEATS_AERO_SECRET_VARIABLE = "SEATS_AERO_SECRET_NAME"
FIRECRAWL_SECRET_VARIABLE = "FIRECRAWL_SECRET_NAME"
PLANNER_EMAIL_VARIABLE = "TRAVEL_SCOUT_PLANNER_EMAIL"
APP_URL_VARIABLE = "TRAVEL_SCOUT_APP_URL"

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


class NoPositioningPricesYet:
    """Stands in until the Firecrawl adapter exists (Stage 5). Finds nothing."""

    def flight_fare(self, origin, destination, on) -> Price | None:
        return None

    def stay(self, city, check_in, nights) -> Price | None:
        return None

    def train_estimate(self, origin, destination) -> Price | None:
        return None


class NoMailerYet:
    """Stands in until email is wired up (issue #13). Refuses to send, so no
    alert history is saved as if one went out."""

    def send(self, email: Email) -> None:
        raise RuntimeError("Email isn't set up in AWS yet (issue #13).")


class NoSpendMeterYet:
    """Stands in until the spend cap exists (issue #12)."""

    def spent_this_month_usd(self) -> Decimal:
        return Decimal(0)


def hosted_engine(environ=os.environ) -> Engine:
    """The Engine with its hosted adapters. Nothing is called until it runs."""
    return Engine(
        award_source=SeatsAeroAwardSource(
            api_key=SecretValue(environ[SEATS_AERO_SECRET_VARIABLE])
        ),
        positioning_prices=NoPositioningPricesYet(),
        model=BedrockModel(),
        mailer=NoMailerYet(),
        clock=SystemClock(),
        storage=DynamoDbStorage(),
        spend_meter=NoSpendMeterYet(),
        planner_email=environ.get(PLANNER_EMAIL_VARIABLE, ""),
        app_url=environ.get(APP_URL_VARIABLE, ""),
    )
