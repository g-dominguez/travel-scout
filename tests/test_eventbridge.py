"""The schedules port's real adapter, with moto's in-process EventBridge.
Nothing leaves the machine. Rule names are made up."""

import boto3
import pytest
from moto import mock_aws

from travel_scout.eventbridge import EventBridgeSchedules
from travel_scout.ports import SchedulesError

BUSY = ("made-up-run-searches", "made-up-build-proposals", "made-up-send-alerts")
DAILY = "made-up-pick-searches-daily"


@pytest.fixture
def events(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        client = boto3.client("events")
        for name in (*BUSY, DAILY):
            client.put_rule(Name=name, ScheduleExpression="rate(5 minutes)")
        yield client


def state(client, name: str) -> str:
    return client.describe_rule(Name=name)["State"]


def test_turning_off_and_on_switches_only_the_named_rules(events):
    schedules = EventBridgeSchedules(BUSY)

    schedules.turn_off()
    schedules.turn_off()  # safe to repeat

    assert [state(events, name) for name in BUSY] == ["DISABLED"] * 3
    assert state(events, DAILY) == "ENABLED"

    schedules.turn_on()

    assert [state(events, name) for name in BUSY] == ["ENABLED"] * 3


def test_a_rule_eventbridge_refuses_fails_with_its_error_code(events):
    schedules = EventBridgeSchedules(("made-up-missing-rule",))

    with pytest.raises(SchedulesError, match="ResourceNotFoundException"):
        schedules.turn_on()


def test_with_no_rule_names_configured_it_fails_rather_than_doing_nothing(events):
    with pytest.raises(SchedulesError, match="TRAVEL_SCOUT_BUSY_RULES"):
        EventBridgeSchedules(()).turn_off()
