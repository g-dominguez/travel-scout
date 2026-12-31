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
    {"kind": "award", "values": [{"field": "origin", "value": "NCE", "quote": "Nice"}], "vague": []}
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


def call_with(engine, route, path: dict, body=None, sub="planner-1"):
    e = event(route, body, sub=sub)
    e["pathParameters"] = path
    response = handle(e, engine)
    return response["statusCode"], json.loads(response["body"])


def test_the_thread_carries_its_proposals_and_opening_one_rechecks_it():
    from test_chat_proposals import World

    world = World()
    world.a_round()
    _, thread = call(world.engine, "GET /briefs/{briefId}", brief_id=world.thread_id)
    [proposal] = thread["proposals"]
    assert proposal["copy_for_the_group"].startswith("XX200")
    path = {"briefId": world.thread_id, "proposalId": proposal["proposal_id"]}

    status, opened = call_with(
        world.engine, "POST /briefs/{briefId}/proposals/{proposalId}/open", path
    )

    assert status == 200
    assert opened["rechecked"] is True
    assert opened["proposal"]["proposal_id"] == proposal["proposal_id"]
    assert opened["calls_used_today"] == 2
    assert call_with(
        world.engine,
        "POST /briefs/{briefId}/proposals/{proposalId}/open",
        path | {"proposalId": "nope"},
    )[0] == 404
    assert call_with(
        world.engine, "POST /briefs/{briefId}/proposals/{proposalId}/open", path, sub="other"
    )[0] == 404


def test_a_stretch_question_is_answered_yes_or_no_through_the_api():
    from test_chat_proposals import World, made_up_seat

    world = World(seats=[made_up_seat(points_per_seat=95_000)])
    world.a_round()
    path = {"briefId": world.thread_id, "number": "1"}
    route = "POST /briefs/{briefId}/stretch/{number}"

    assert call_with(world.engine, route, path, {"answer": "maybe"})[0] == 400
    assert call_with(world.engine, route, path | {"number": "x"}, {"answer": "yes"})[0] == 404
    assert call_with(world.engine, route, path | {"number": "2"}, {"answer": "yes"})[0] == 404
    status, thread = call_with(world.engine, route, path, {"answer": "yes"})

    assert status == 200
    assert thread["approved_version"] == 2
    [question] = [m for m in thread["messages"] if m["kind"] == "stretch question"]
    assert question["stretch"]["answer"] == "yes"


def test_booked_and_stop_end_the_brief_through_the_api():
    from test_chat_proposals import World

    booked, stopped = World(), World()

    status, thread = call(booked.engine, "POST /briefs/{briefId}/booked", brief_id=booked.thread_id)
    assert (status, thread["ended_because"]) == (200, "booked")
    status, thread = call(stopped.engine, "POST /briefs/{briefId}/stop", brief_id=stopped.thread_id)
    assert (status, thread["ended_because"]) == (200, "stopped")


def test_the_thread_carries_its_proposals_grouped_by_day_and_hub_with_alert_labels():
    from test_chat_proposals import World

    world = World()
    world.a_round()
    world.engine.send_alerts()

    _, thread = call(world.engine, "GET /briefs/{briefId}", brief_id=world.thread_id)

    [proposal] = thread["proposals"]
    [day] = thread["days"]
    [hub] = day["hubs"]
    [line] = hub["lines"]
    assert line["proposal_id"] == proposal["proposal_id"]
    assert line["change"] == "New"


def test_the_thread_carries_the_picks_with_proposal_ids_to_open_them():
    from test_chat_proposals import World

    world = World()
    world.a_round()

    _, thread = call(world.engine, "GET /briefs/{briefId}", brief_id=world.thread_id)

    [proposal] = thread["proposals"]
    [pick] = thread["picks"]["picks"]  # one Proposal wins both
    assert pick["proposal_id"] == proposal["proposal_id"]
    assert pick["title"] == "Fewest points and least cash"
    assert pick["price"].endswith(", whole trip")
    assert thread["picks"]["trade"] is None
    [line] = [x for d in thread["days"] for h in d["hubs"] for x in h["lines"]]
    assert line["cards"]  # what each Booking Group pays from each card
