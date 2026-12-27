"""The chat API adapter: HTTP API events in, the Engine called, JSON out.
Uses the in-memory Engine and a fake model; no AWS."""

import base64
import json
from datetime import datetime, timezone

from travel_scout.chat_api import handle
from travel_scout.engine import Engine
from travel_scout.fakes import (
    FakeAwardSource,
    FakeClock,
    FakeMailer,
    FakeModel,
    FakePositioningPrices,
    FakeSpendMeter,
    InMemoryStorage,
)

READ_NICE = json.dumps(
    {"values": [{"field": "origin", "value": "NCE", "quote": "Nice"}], "vague": []}
)


def make_engine(*replies: str) -> Engine:
    return Engine(
        award_source=FakeAwardSource(),
        positioning_prices=FakePositioningPrices(),
        model=FakeModel(list(replies)),
        mailer=FakeMailer(),
        clock=FakeClock(datetime(2027, 2, 1, 12, tzinfo=timezone.utc)),
        storage=InMemoryStorage(),
        spend_meter=FakeSpendMeter(),
        planner_email="planner@example.com",
        app_url="https://travel-scout.example",
    )


def event(route: str, body=None, brief_id: str | None = None, sub: str | None = "planner-1"):
    e = {"routeKey": route, "requestContext": {}}
    if sub:
        e["requestContext"] = {"authorizer": {"jwt": {"claims": {"sub": sub}}}}
    if brief_id:
        e["pathParameters"] = {"briefId": brief_id}
    if body is not None:
        e["body"] = json.dumps(body)
    return e


def call(engine, *args, **kwargs):
    response = handle(event(*args, **kwargs), engine)
    return response["statusCode"], json.loads(response["body"])


def test_a_prompt_opens_a_thread_owned_by_the_signed_in_planner():
    engine = make_engine(READ_NICE, "Where to, and who's going?")

    status, thread = call(engine, "POST /briefs", {"text": "From Nice"})

    assert status == 201
    assert thread["owner_id"] == "planner-1"
    assert thread["status"] == "drafting"
    assert thread["calls_a_day"] == 0
    assert [(m["kind"], m["text"]) for m in thread["messages"]] == [
        ("planner", "From Nice"),
        ("question", "Where to, and who's going?"),
    ]
    status, listed = call(engine, "GET /briefs")
    assert listed["threads"] == [
        {
            "thread_id": thread["thread_id"],
            "title": "From Nice",
            "status": "drafting",
            "pending_version": None,
        }
    ]


def test_messages_and_approve_go_to_the_thread_and_answer_with_it():
    engine = make_engine(READ_NICE, "Q1", json.dumps({"values": [], "vague": []}), "Q2")
    _, thread = call(engine, "POST /briefs", {"text": "From Nice"})
    brief_id = thread["thread_id"]

    status, thread = call(engine, "POST /briefs/{briefId}/messages", {"text": "hm"}, brief_id)
    assert status == 200
    assert thread["messages"][-1]["text"] == "Q2"

    status, thread = call(engine, "POST /briefs/{briefId}/approve", {"version": 1}, brief_id)
    assert status == 200
    assert thread["messages"][-1]["text"] == (
        "Version 1 isn't the latest card. Approve the latest one."
    )


def test_another_owners_thread_or_none_is_not_found():
    engine = make_engine(READ_NICE, "Q1")
    _, thread = call(engine, "POST /briefs", {"text": "From Nice"})

    assert call(engine, "GET /briefs/{briefId}", brief_id=thread["thread_id"], sub="other")[0] == 404
    assert call(engine, "GET /briefs/{briefId}", brief_id="nope")[0] == 404
    assert call(engine, "GET /briefs", sub="other")[1] == {"threads": []}


def test_requests_without_a_planner_or_with_bad_bodies_are_refused():
    engine = make_engine()

    assert call(engine, "GET /briefs", sub=None)[0] == 401
    assert call(engine, "POST /briefs", {"text": "  "})[0] == 400
    assert call(engine, "POST /briefs", {"text": "x" * 4_001})[0] == 400
    bad = event("POST /briefs")
    bad["body"] = "not json"
    assert handle(bad, engine)["statusCode"] == 400


def test_a_base64_body_is_read():
    engine = make_engine(READ_NICE, "Q1")
    e = event("POST /briefs")
    e["body"] = base64.b64encode(json.dumps({"text": "From Nice"}).encode()).decode()
    e["isBase64Encoded"] = True

    assert handle(e, engine)["statusCode"] == 201
