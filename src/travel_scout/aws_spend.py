"""The AWS side of the spend meter (see `travel_scout.spend`).

- `BudgetSpend`: AWS's month-to-date spend, read from the stack's AWS Budget
  (`DescribeBudget`, `CalculatedSpend.ActualSpend`). The same budget sends the
  80% alarm email, so the switch and the alarm count the same AWS costs.
  Budgets are free to read; Cost Explorer's API would cost $0.01 a request.
  AWS updates a budget's spend a few times a day, so the reading lags.
- `DynamoDbFirecrawlCredits`: Firecrawl credits kept per month on the
  Travel Scout table, item `SPEND` / `FIRECRAWL_CREDITS#YYYY-MM`: the month's
  total in `credits`, and each UTC day's count per use in fields like
  `cash#2027-02-14`. One atomic update adds to both, so two jobs can't lose
  each other's credits and the counts always agree.
"""

import time
from datetime import date
from decimal import Decimal

from travel_scout.dynamodb import PARTITION_KEY, SORT_KEY
from travel_scout.ports import SpendMeterError
from travel_scout.spend import day_field, month_of_day

BUDGET_NAME_VARIABLE = "TRAVEL_SCOUT_BUDGET_NAME"
BUDGET_ACCOUNT_VARIABLE = "TRAVEL_SCOUT_BUDGET_ACCOUNT"
DEFAULT_BUDGET_NAME = "travel-scout-monthly-cap"
SPEND_CAP_VARIABLE = "TRAVEL_SCOUT_SPEND_CAP_USD"
USD_PER_CREDIT_VARIABLE = "TRAVEL_SCOUT_FIRECRAWL_USD_PER_CREDIT"

BUDGET_READ_KEPT_FOR_SECONDS = 600
"""How long a warm Lambda reuses a budget reading. AWS refreshes it only a
few times a day, so this just saves calls within and between runs."""

_SPEND = "SPEND"


class SpendUnknown(SpendMeterError):
    """The AWS spend couldn't be read. The Engine then treats the cap as
    reached, so nothing that costs money runs without knowing the spend."""


class BudgetSpend:
    """Called for AWS's month-to-date spend in USD, from one AWS Budget."""

    def __init__(
        self,
        *,
        budget_name: str,
        account_id: str | None = None,
        client=None,
        sts_client=None,
        monotonic=time.monotonic,
    ) -> None:
        self._budget_name = budget_name
        self._account_id = account_id
        self._client = client
        self._sts_client = sts_client
        self._monotonic = monotonic
        self._spent: Decimal | None = None
        self._read_at = 0.0

    def __call__(self) -> Decimal:
        now = self._monotonic()
        if self._spent is None or now - self._read_at > BUDGET_READ_KEPT_FOR_SECONDS:
            self._spent = self._read()
            self._read_at = now
        return self._spent

    def _read(self) -> Decimal:
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            budget = self._budgets().describe_budget(
                AccountId=self._account(), BudgetName=self._budget_name
            )["Budget"]
        except ClientError as e:
            code = e.response.get("Error", {}).get("Code", "unknown error")
            raise SpendUnknown(
                f"Couldn't read budget {self._budget_name} ({code})."
            ) from None
        except BotoCoreError as e:
            raise SpendUnknown(
                f"Couldn't read budget {self._budget_name} ({type(e).__name__})."
            ) from None
        calculated = budget.get("CalculatedSpend")
        if calculated is None:
            # A new budget has no spend worked out yet.
            return Decimal(0)
        actual = calculated["ActualSpend"]
        if actual.get("Unit") != "USD":
            raise SpendUnknown(
                f"Budget {self._budget_name} reports spend in {actual.get('Unit')}, not USD."
            )
        return Decimal(actual["Amount"])

    def _account(self) -> str:
        if self._account_id is None:
            if self._sts_client is None:
                import boto3

                self._sts_client = boto3.client("sts")
            self._account_id = self._sts_client.get_caller_identity()["Account"]
        return self._account_id

    def _budgets(self):
        if self._client is None:
            import boto3

            # Budgets is a global service served from us-east-1.
            self._client = boto3.client("budgets", region_name="us-east-1")
        return self._client


class DynamoDbFirecrawlCredits:
    """Firecrawl credits per month on the Travel Scout table."""

    def __init__(self, *, table_name: str, client=None) -> None:
        self._table = table_name
        self._client = client

    def add(self, day: date, use: str, credits: int) -> None:
        """Adds to the month's total and to the day's count for `use` in one
        update, so the two never disagree."""
        self._dynamodb().update_item(
            TableName=self._table,
            Key=self._key(month_of_day(day)),
            UpdateExpression="ADD credits :n, #day :n",
            ExpressionAttributeNames={"#day": day_field(day, use)},
            ExpressionAttributeValues={":n": {"N": str(int(credits))}},
        )

    def used_on(self, day: date, use: str) -> int:
        item = self._item(month_of_day(day))
        field = day_field(day, use)
        return 0 if item is None or field not in item else int(item[field]["N"])

    def used(self, month: str) -> int:
        item = self._item(month)
        return 0 if item is None else int(item["credits"]["N"])

    def _item(self, month: str) -> dict | None:
        return (
            self._dynamodb()
            .get_item(TableName=self._table, Key=self._key(month), ConsistentRead=True)
            .get("Item")
        )

    @staticmethod
    def _key(month: str) -> dict:
        return {
            PARTITION_KEY: {"S": _SPEND},
            SORT_KEY: {"S": f"FIRECRAWL_CREDITS#{month}"},
        }

    def _dynamodb(self):
        if self._client is None:
            import boto3

            self._client = boto3.client("dynamodb")
        return self._client
