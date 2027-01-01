"""The chat API adapter: HTTP API events in, the Engine called, JSON out.
Uses the in-memory Engine and a fake model; no AWS."""

import base64
import json
from datetime import datetime, timezone

import pytest

from travel_scout.chat_api import SignIn, handle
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


def make_engine(*replies: str, model=None, storage=None) -> Engine:
    return Engine(
        award_source=FakeAwardSource(),
        positioning_prices=FakePositioningPrices(),
        model=model or FakeModel(list(replies)),
        mailer=FakeMailer(),
        clock=FakeClock(datetime(2027, 2, 1, 12, tzinfo=timezone.utc)),
        storage=storage or InMemoryStorage(),
        spend_meter=FakeSpendMeter(),
        planner_email="planner@example.com",
        app_url="https://travel-scout.example",
    )


# Made-up sign-in values: a Travel Tabby pool and web client, and the Planner
# allow-list the Lambda is given.
ISSUER = "https://cognito-idp.us-east-1.amazonaws.com/us-east-1_TabbyMadeUp"
CLIENT_ID = "tabby-web-client-made-up"
SIGN_IN = SignIn(
    issuer=ISSUER, client_id=CLIENT_ID, planner_emails=frozenset({"planner@example.com"})
)


def claims_for(sub: str, **overrides) -> dict:
    """The claims API Gateway passes on for a Travel Tabby ID token: every
    value a string."""
    return {
        "sub": sub,
        "iss": ISSUER,
        "aud": CLIENT_ID,
        "token_use": "id",
        "email": "planner@example.com",
        "email_verified": "true",
    } | overrides


def event(
    route: str,
    body=None,
    brief_id: str | None = None,
    sub: str | None = "planner-1",
    **claims,
):
    e = {"routeKey": route, "requestContext": {}}
    if sub:
        e["requestContext"] = {"authorizer": {"jwt": {"claims": claims_for(sub, **claims)}}}
    if brief_id:
        e["pathParameters"] = {"briefId": brief_id}
    if body is not None:
        e["body"] = json.dumps(body)
    return e


def call(engine, *args, **kwargs):
    response = handle(event(*args, **kwargs), engine, SIGN_IN)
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
    assert handle(bad, engine, SIGN_IN)["statusCode"] == 400


def test_only_a_verified_email_on_the_planner_allow_list_gets_in():
    """Travel Tabby's pool holds every Traveler, so signing in isn't enough."""
    engine = make_engine()

    assert call(engine, "GET /briefs", email="Planner@Example.com")[0] == 200
    assert call(engine, "GET /briefs", email="traveler@example.com")[0] == 403
    assert call(engine, "GET /briefs", email_verified="false")[0] == 403
    no_email = event("GET /briefs")
    del no_email["requestContext"]["authorizer"]["jwt"]["claims"]["email"]
    assert handle(no_email, engine, SIGN_IN)["statusCode"] == 403
    nobody_listed = SignIn(issuer=ISSUER, client_id=CLIENT_ID, planner_emails=frozenset())
    assert handle(event("GET /briefs"), engine, nobody_listed)["statusCode"] == 403


def test_a_token_from_another_pool_or_client_is_refused():
    """API Gateway checks these first; the Lambda checks again, so a wrong
    authorizer setting can't let Scout's old pool or Travel Tabby's demo in."""
    engine = make_engine()
    demo = "https://cognito-idp.us-east-1.amazonaws.com/us-east-1_DemoMadeUp"

    assert call(engine, "GET /briefs", iss=demo)[0] == 401
    assert call(engine, "GET /briefs", aud="another-client")[0] == 401
    # An access token names its client in client_id, not aud.
    access = {"aud": None, "client_id": CLIENT_ID, "token_use": "access", "email": None}
    assert call(engine, "GET /briefs", **access)[0] == 403  # no email in it


def test_the_lambda_reads_its_sign_in_settings_and_never_keeps_the_token(
    monkeypatch, caplog
):
    """The token also works on Travel Tabby's API (ADR 0005): it's never
    logged, stored or shown to the model."""
    from travel_scout import chat_api, handlers

    model, storage = FakeModel([READ_NICE, "Where to?"]), InMemoryStorage()
    engine = make_engine(model=model, storage=storage)
    monkeypatch.setattr(handlers, "engine", lambda: engine)
    monkeypatch.setenv(chat_api.ISSUER_VARIABLE, ISSUER)
    monkeypatch.setenv(chat_api.CLIENT_ID_VARIABLE, CLIENT_ID)
    monkeypatch.setenv(chat_api.PLANNER_EMAILS_VARIABLE, " Planner@Example.com ,other@example.com")
    token = "eyJmade-up-token-value"
    e = event("POST /briefs", {"text": "From Nice"})
    e["headers"] = {"authorization": f"Bearer {token}"}

    with caplog.at_level("DEBUG"):
        response = chat_api.handler(e, None)
        listed = chat_api.handler(event("GET /briefs", email="other@example.com"), None)

    assert response["statusCode"] == 201
    assert listed["statusCode"] == 200
    assert token not in response["body"]
    assert token not in caplog.text
    assert not any(token in prompt for prompt in model.prompts)
    [thread_id] = storage.thread_ids()
    assert token not in repr(storage.thread(thread_id))


def test_the_lambda_lets_nobody_in_without_its_sign_in_settings(monkeypatch):
    from travel_scout import chat_api, handlers

    monkeypatch.setattr(handlers, "engine", make_engine)
    for name in (
        chat_api.ISSUER_VARIABLE,
        chat_api.CLIENT_ID_VARIABLE,
        chat_api.PLANNER_EMAILS_VARIABLE,
    ):
        monkeypatch.delenv(name, raising=False)

    assert chat_api.handler(event("GET /briefs"), None)["statusCode"] in (401, 403)


def test_a_base64_body_is_read():
    engine = make_engine(READ_NICE, "Q1")
    e = event("POST /briefs")
    e["body"] = base64.b64encode(json.dumps({"text": "From Nice"}).encode()).decode()
    e["isBase64Encoded"] = True

    assert handle(e, engine, SIGN_IN)["statusCode"] == 201


def call_with(engine, route, path: dict, body=None, sub="planner-1"):
    e = event(route, body, sub=sub)
    e["pathParameters"] = path
    response = handle(e, engine, SIGN_IN)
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


def test_booked_ends_the_brief_through_the_api():
    from test_chat_proposals import World

    booked = World()

    status, thread = call(booked.engine, "POST /briefs/{briefId}/booked", brief_id=booked.thread_id)
    assert (status, thread["status"], thread["ended_because"]) == (200, "ended", "booked")


@pytest.mark.parametrize("pause", ["POST /briefs/{briefId}/pause", "POST /briefs/{briefId}/stop"])
def test_pause_and_resume_through_the_api_with_stop_still_pausing(pause):
    from test_chat_proposals import World

    world = World()

    status, thread = call(world.engine, pause, brief_id=world.thread_id)
    assert (status, thread["status"], thread["ended_because"]) == (200, "paused", None)
    status, thread = call(world.engine, "POST /briefs/{briefId}/resume", brief_id=world.thread_id)
    assert (status, thread["status"]) == (200, "running")
    assert thread["messages"][-1]["kind"] == "resumed"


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


def test_a_cash_brief_thread_carries_its_cash_proposals_by_day_and_the_cheapest_pick():
    from datetime import date, timedelta
    from decimal import Decimal

    from briefs import cash_brief
    from test_cash_searches import FIRST_DAY, World
    from travel_scout.brief import BriefHistory, Cabin
    from travel_scout.chat import Thread
    from travel_scout.ports import (
        CashFareResult,
        CashFlight,
        CashResult,
        CashSearch,
        CashSearchRecord,
        CashSegment,
    )

    world = World(now=FIRST_DAY - timedelta(days=2))
    brief = cash_brief()  # 2 adults and a child, $2,400 limit
    brief_id = world.storage.add_thread(Thread(owner_id=brief.owner_id, messages=(), card_version=1))
    world.storage.save_brief(brief_id, BriefHistory(brief))
    world.engine.approve(brief_id, 1)
    search = CashSearch("DEN", "/m/04jpl", date(2027, 5, 4), Cabin.ECONOMY)
    seen = world.clock.now()
    segment = CashSegment("XX", "101", "DEN", "LHR", "2027-05-04T09:00:00", "2027-05-05T07:00:00", "economy")
    world.storage.save_cash_result(
        brief_id,
        CashResult(
            search,
            seen,
            CashFareResult(
                flights=(CashFlight(Decimal(2_700), "USD", 1, 600, (segment,), True),),
                price_level="high",
                lowest_price=None,
                search_url="https://flights.example/search",
                credits=5,
            ),
        ),
    )
    world.storage.record_cash_search(CashSearchRecord(brief_id, search, seen + timedelta(hours=1), "blocked"))

    _, thread = call(world.engine, "GET /briefs/{briefId}", brief_id=brief_id)

    [day] = thread["cash_days"]
    assert day["day"] == "2027-05-04"
    [cabin] = day["cabins"]
    [proposal] = cabin["proposals"]
    assert cabin["cabin"] == "economy"
    assert (proposal["price"], proposal["per_person"], proposal["currency"]) == ("2700", "900.00", "USD")
    assert proposal["over_cash_limit"] is True
    assert proposal["as_of"] == "2027-05-02"
    assert proposal["lowest_seen"] == {"price": "2700", "currency": "USD", "on": "2027-05-02"}
    assert proposal["search_url"] == "https://flights.example/search"
    assert thread["cash_pick"] == {"proposal_id": proposal["proposal_id"], "cabin": None}
    assert (thread["days"], thread["picks"]["picks"]) == ([], [])
