"""The hosted wiring, with moto's in-process stand-ins for AWS: secrets read
by name at run time, and the admin command line on the DynamoDB table.
Nothing leaves the machine. Secret values and data are made up."""

import io
import json
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

from travel_scout import handlers
from travel_scout.admin import run
from travel_scout.dynamodb import DynamoDbStorage, create_table
from travel_scout.engine import NO_TRANSFER_PARTNERS
from travel_scout.hosted import SecretUnavailable, SecretValue, hosted_engine
from travel_scout.ses import MailerError

EXAMPLES = Path(__file__).parent.parent / "docs" / "examples"
MADE_UP_KEY = "made-up-key-not-real"


@pytest.fixture
def aws(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        yield


def test_a_secret_is_read_by_name_and_reused_for_a_few_minutes(aws):
    client = boto3.client("secretsmanager")
    client.create_secret(Name="travel-scout/seats-aero-api-key", SecretString=MADE_UP_KEY)
    clock = [0.0]
    secret = SecretValue(
        "travel-scout/seats-aero-api-key", client=client, monotonic=lambda: clock[0]
    )

    assert secret() == MADE_UP_KEY
    client.put_secret_value(
        SecretId="travel-scout/seats-aero-api-key", SecretString="rotated-made-up-key"
    )
    clock[0] = 60
    assert secret() == MADE_UP_KEY
    clock[0] = 301
    assert secret() == "rotated-made-up-key"
    assert MADE_UP_KEY not in repr(secret)


def test_a_missing_secret_fails_loudly_naming_the_secret(aws):
    secret = SecretValue("travel-scout/missing", client=boto3.client("secretsmanager"))

    with pytest.raises(SecretUnavailable, match="travel-scout/missing"):
        secret()


def test_the_hosted_engine_builds_without_reading_any_secret(aws):
    engine = hosted_engine(
        {
            "TRAVEL_SCOUT_TABLE": "t",
            "SEATS_AERO_SECRET_NAME": "travel-scout/seats-aero-api-key",
            "FIRECRAWL_SECRET_NAME": "travel-scout/firecrawl-api-key",
        }
    )

    assert engine is not None


def table(aws) -> DynamoDbStorage:
    client = boto3.client("dynamodb")
    create_table(client, "travel-scout-test")
    return DynamoDbStorage(table_name="travel-scout-test", client=client)


def test_the_admin_command_line_adds_a_running_brief_and_shows_it(aws):
    storage = table(aws)
    out = io.StringIO()

    run(["keep-transfer-partners", str(EXAMPLES / "transfer-partners.example.json")], storage, out)
    run(["add-brief", str(EXAMPLES / "brief.example.json")], storage, out)
    [brief_id] = storage.brief_ids()
    run(["show", brief_id], storage, out)

    text = out.getvalue()
    assert f"Brief {brief_id} approved and running." in text
    assert "Calls today: 0 of 600" in text
    assert "Proposals: 0" in text


def test_the_admin_command_line_refuses_an_invalid_brief_with_reasons(aws, tmp_path):
    brief = json.loads((EXAMPLES / "brief.example.json").read_text())
    brief["cash_limit"] = None
    path = tmp_path / "brief.json"
    path.write_text(json.dumps(brief))
    storage = table(aws)
    out = io.StringIO()

    assert run(["add-brief", str(path)], storage, out) == 1
    assert "- No Cash Limit" in out.getvalue()


def test_the_admin_command_line_pauses_and_resumes_a_brief(aws):
    storage = table(aws)
    run(["add-brief", str(EXAMPLES / "brief.example.json")], storage, io.StringIO())
    [brief_id] = storage.brief_ids()

    out = io.StringIO()
    run(["pause", brief_id], storage, out)
    run(["show", brief_id], storage, out)
    assert f"Brief {brief_id} paused." in out.getvalue()
    assert f"Brief {brief_id}: paused" in out.getvalue()

    out = io.StringIO()
    run(["resume", brief_id], storage, out)
    run(["show", brief_id], storage, out)
    assert f"Brief {brief_id} resumed." in out.getvalue()
    assert f"Brief {brief_id}: running" in out.getvalue()


def test_each_handler_runs_its_engine_operation_on_the_hosted_table(aws, monkeypatch):
    # No running Brief, so no job needs the model, seats.aero or Firecrawl.
    create_table(boto3.client("dynamodb"), "travel-scout-test")
    monkeypatch.setenv("TRAVEL_SCOUT_TABLE", "travel-scout-test")
    monkeypatch.setenv("SEATS_AERO_SECRET_NAME", "travel-scout/seats-aero-api-key")
    monkeypatch.setenv("FIRECRAWL_SECRET_NAME", "travel-scout/firecrawl-api-key")
    monkeypatch.setenv("TRAVEL_SCOUT_BUDGET_NAME", "travel-scout-monthly-cap")
    boto3.client("budgets", region_name="us-east-1").create_budget(
        AccountId="123456789012",
        Budget={
            "BudgetName": "travel-scout-monthly-cap",
            "BudgetLimit": {"Amount": "25", "Unit": "USD"},
            "TimeUnit": "MONTHLY",
            "BudgetType": "COST",
        },
    )
    monkeypatch.setattr(handlers, "_engine", None)
    monkeypatch.setattr(handlers, "_credits", None)
    monkeypatch.setattr(handlers, "_tokens", None)

    assert handlers.pick_searches({}, None) == {
        "job": "pick_searches",
        "briefs": {},
        "warnings": [],
        "credits": {"positioning": 0, "cash": 0},
        "model_tokens": {"input": 0, "output": 0, "calls": 0},
    }
    assert handlers.run_searches({}, None)["briefs"] == {}
    assert handlers.build_proposals({}, None)["warnings"] == [NO_TRANSFER_PARTNERS]


def hosted_env(monkeypatch, **extra) -> None:
    create_table(boto3.client("dynamodb"), "travel-scout-test")
    monkeypatch.setenv("TRAVEL_SCOUT_TABLE", "travel-scout-test")
    monkeypatch.setenv("SEATS_AERO_SECRET_NAME", "travel-scout/seats-aero-api-key")
    monkeypatch.setenv("FIRECRAWL_SECRET_NAME", "travel-scout/firecrawl-api-key")
    for name, value in extra.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(handlers, "_engine", None)
    monkeypatch.setattr(handlers, "_credits", None)
    monkeypatch.setattr(handlers, "_tokens", None)


def ses_sent_messages() -> list:
    """What moto's in-process SES accepted. Nothing leaves the machine."""
    from moto.core import DEFAULT_ACCOUNT_ID
    from moto.ses.models import ses_backends

    return ses_backends[DEFAULT_ACCOUNT_ID]["us-east-1"].sent_messages


def test_the_alerts_job_sends_nothing_with_no_running_brief(aws, monkeypatch):
    hosted_env(monkeypatch, TRAVEL_SCOUT_PLANNER_EMAIL="planner@example.com")

    assert handlers.send_alerts({}, None) == {
        "job": "send_alerts",
        "briefs": {},
        "warnings": [],
        "credits": {"positioning": 0, "cash": 0},
        "model_tokens": {"input": 0, "output": 0, "calls": 0},
    }
    assert ses_sent_messages() == []


def test_the_alerts_job_sends_one_test_email_through_ses_when_asked(aws, monkeypatch):
    hosted_env(
        monkeypatch,
        TRAVEL_SCOUT_PLANNER_EMAIL="planner@example.com",
        TRAVEL_SCOUT_SENDER_EMAIL="scout@example.com",
        TRAVEL_SCOUT_APP_URL="https://scout.example.com",
    )
    boto3.client("sesv2").create_email_identity(EmailIdentity="scout@example.com")

    result = handlers.send_alerts({"test_email": True}, None)

    assert result["job"] == "send_alerts"
    assert result["test_email"] == "sent to the Planner"
    [message] = ses_sent_messages()
    assert message.source == "scout@example.com"
    assert message.destinations["ToAddresses"] == ["planner@example.com"]
    assert "https://scout.example.com" in message.body


def test_the_alerts_job_fails_loudly_when_ses_refuses(aws, monkeypatch):
    # No SES identity for the sender, so SES rejects the send.
    hosted_env(
        monkeypatch,
        TRAVEL_SCOUT_PLANNER_EMAIL="planner@example.com",
        TRAVEL_SCOUT_SENDER_EMAIL="scout@example.com",
    )

    with pytest.raises(MailerError, match="MessageRejected"):
        handlers.send_alerts({"test_email": True}, None)


def test_without_a_readable_budget_the_jobs_that_cost_money_pause_and_say_why(
    aws, monkeypatch
):
    hosted_env(monkeypatch, TRAVEL_SCOUT_BUDGET_NAME="travel-scout-no-such-budget")

    [warning] = handlers.pick_searches({}, None)["warnings"]

    assert "travel-scout-no-such-budget" in warning
    assert "paused" in warning


def test_each_jobs_summary_gives_the_firecrawl_credits_it_spent_by_use(aws, monkeypatch):
    hosted_env(monkeypatch)
    handlers.run_searches({}, None)
    # What the last run spent stays in the warm Lambda's counter.
    handlers._credits.for_use("cash")(5)
    handlers._credits.for_use("positioning")(3)
    assert handlers._credits.this_run() == {"positioning": 3, "cash": 5}

    result = handlers.run_searches({}, None)

    assert result["credits"] == {"positioning": 0, "cash": 0}


def test_each_jobs_summary_gives_the_model_tokens_its_run_used(aws, monkeypatch):
    hosted_env(monkeypatch)
    handlers.run_searches({}, None)
    # What the last run used stays in the warm Lambda's counter.
    handlers._tokens.used(5_000, 900)

    def build_with_two_model_calls():
        # Stands in for the model's replies: the hosted one would call Bedrock.
        handlers._tokens.used(1_000, 200)
        handlers._tokens.used(2_000, 300)

    monkeypatch.setattr(handlers._engine, "build_proposals", build_with_two_model_calls)

    result = handlers.build_proposals({}, None)

    assert result["model_tokens"] == {"input": 3_000, "output": 500, "calls": 2}
