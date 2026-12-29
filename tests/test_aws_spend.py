"""The AWS spend meter adapters, with moto's in-process stand-ins for AWS
Budgets and DynamoDB. Nothing leaves the machine; amounts are made up."""

from datetime import datetime, timezone
from decimal import Decimal

import boto3
import pytest
from moto import mock_aws

from travel_scout.aws_spend import BudgetSpend, DynamoDbFirecrawlCredits, SpendUnknown
from travel_scout.dynamodb import create_table
from travel_scout.fakes import FakeClock
from travel_scout.ports import SpendMeterError
from travel_scout.spend import FirecrawlCreditCounter, MonthlySpend

ACCOUNT = "123456789012"  # moto's account
BUDGET = "travel-scout-monthly-cap"


@pytest.fixture
def aws(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        yield


def budgets_with_spend(amount: str):
    client = boto3.client("budgets", region_name="us-east-1")
    client.create_budget(
        AccountId=ACCOUNT,
        Budget={
            "BudgetName": BUDGET,
            "BudgetLimit": {"Amount": "25", "Unit": "USD"},
            "TimeUnit": "MONTHLY",
            "BudgetType": "COST",
            "CalculatedSpend": {"ActualSpend": {"Amount": amount, "Unit": "USD"}},
        },
    )
    return client


def test_aws_spend_is_the_budgets_actual_spend_this_month(aws):
    client = budgets_with_spend("12.3456")

    assert BudgetSpend(budget_name=BUDGET, account_id=ACCOUNT, client=client)() == (
        Decimal("12.3456")
    )


def test_the_account_is_looked_up_when_not_given(aws):
    client = budgets_with_spend("3.10")

    assert BudgetSpend(budget_name=BUDGET, client=client)() == Decimal("3.10")


def test_a_reading_is_reused_for_ten_minutes(aws):
    client = budgets_with_spend("1.00")
    clock = [0.0]
    spend = BudgetSpend(
        budget_name=BUDGET, account_id=ACCOUNT, client=client, monotonic=lambda: clock[0]
    )
    assert spend() == Decimal("1.00")

    client.delete_budget(AccountId=ACCOUNT, BudgetName=BUDGET)
    clock[0] = 599
    assert spend() == Decimal("1.00")
    clock[0] = 601
    with pytest.raises(SpendUnknown):
        spend()


def test_a_missing_budget_is_an_unreadable_spend_naming_the_budget(aws):
    spend = BudgetSpend(
        budget_name="travel-scout-missing",
        account_id=ACCOUNT,
        client=boto3.client("budgets", region_name="us-east-1"),
    )

    with pytest.raises(SpendMeterError, match="travel-scout-missing"):
        spend()


def test_firecrawl_credits_add_up_per_month_on_the_table(aws):
    dynamodb = boto3.client("dynamodb")
    create_table(dynamodb, "travel-scout-test")
    credits = DynamoDbFirecrawlCredits(table_name="travel-scout-test", client=dynamodb)

    credits.add("2027-02", 5)
    credits.add("2027-02", 2)
    credits.add("2027-03", 5)

    assert credits.used("2027-02") == 7
    assert credits.used("2027-03") == 5
    assert credits.used("2027-04") == 0


def test_the_meter_adds_this_months_credits_to_the_aws_spend(aws):
    client = budgets_with_spend("20.00")
    dynamodb = boto3.client("dynamodb")
    create_table(dynamodb, "travel-scout-test")
    credits = DynamoDbFirecrawlCredits(table_name="travel-scout-test", client=dynamodb)
    clock = FakeClock(datetime(2027, 2, 14, tzinfo=timezone.utc))
    FirecrawlCreditCounter(credits, clock)(500)

    meter = MonthlySpend(
        aws_spend=BudgetSpend(budget_name=BUDGET, account_id=ACCOUNT, client=client),
        credits=credits,
        usd_per_credit=Decimal("0.004"),  # made up
        clock=clock,
    )

    assert meter.spent_this_month_usd() == Decimal("22.000")
