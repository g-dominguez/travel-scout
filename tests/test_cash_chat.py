"""Writing a Cash Brief in the chat, at the Engine seam: the model tells a
cash request from an award one, reads the values, and asks when it can't
tell. A city name becomes a Google city code through the place lookup, shown
on the card for approval. Approval checks the daily allowance. All replies,
places and codes are made up."""

import json
from datetime import datetime, timezone

from travel_scout.brief import BookingGroup, Brief, CashBrief
from travel_scout.chat import MessageKind
from travel_scout.engine import Engine
from travel_scout.fakes import (
    FakeAwardSource,
    FakeClock,
    FakeMailer,
    FakeModel,
    FakePlaces,
    FakePositioningPrices,
    FakeSchedules,
    FakeSpendMeter,
    InMemoryStorage,
)
from travel_scout.ports import PlaceSuggestion

NOW = datetime(2027, 4, 1, 12, tzinfo=timezone.utc)

LONDON = [
    PlaceSuggestion(id="/m/04jpl", kind="city", name="London, United Kingdom", city="London"),
    PlaceSuggestion(id="LHR", kind="airport", name="Heathrow Airport", city="London"),
    PlaceSuggestion(id="LGW", kind="airport", name="Gatwick Airport", city="London"),
    PlaceSuggestion(id="/m/0b1t1", kind="city", name="London, Ontario, Canada", city="London"),
    PlaceSuggestion(id="YXU", kind="airport", name="London International Airport", city="London"),
]

CASH_PROMPT = (
    "Cash fares for 2 adults and 1 child from DEN to London, leaving May 4 "
    "2027, there by May 6, economy or premium economy, under $2,400 total"
)


def reply(kind: str | None, *values: dict, vague: tuple[dict, ...] = ()) -> str:
    """A recorded reply from the model. `kind` None leaves it out."""
    body = {"values": list(values), "vague": list(vague)}
    if kind is not None:
        body["kind"] = kind
    return json.dumps(body)


CASH_VALUES = (
    {"field": "origin", "airports": ["DEN"], "quote": "from DEN"},
    {"field": "destination", "city": "London", "quote": "to London"},
    {"field": "leave_no_earlier_than", "value": "2027-05-04", "quote": "leaving May 4 2027"},
    {"field": "arrive_by", "value": "2027-05-06", "quote": "there by May 6"},
    {"field": "travelers", "adults": 2, "children": 1, "quote": "2 adults and 1 child"},
    {
        "field": "acceptable_cabins",
        "value": ["economy", "premium economy"],
        "quote": "economy or premium economy",
    },
    {"field": "cash_limit", "value": 2400, "quote": "under $2,400 total"},
)


def make_engine(model, places=None, schedules=None, award_source=None) -> Engine:
    return Engine(
        award_source=award_source or FakeAwardSource(),
        positioning_prices=FakePositioningPrices(),
        model=model,
        mailer=FakeMailer(),
        clock=FakeClock(NOW),
        storage=InMemoryStorage(),
        spend_meter=FakeSpendMeter(),
        planner_email="planner@example.com",
        app_url="https://travel-scout.example",
        places=places if places is not None else FakePlaces({"London": LONDON}),
        schedules=schedules,
    )


def rows(card) -> dict[str, str]:
    return {row.label: row.value for row in card.rows}


def test_a_cash_request_becomes_a_cash_brief_card_with_the_city_shown():
    places = FakePlaces({"London": LONDON})
    engine = make_engine(FakeModel([reply("cash", *CASH_VALUES)]), places)

    thread_id = engine.start_thread(owner_id="planner-1", prompt=CASH_PROMPT)

    thread = engine.thread(thread_id)
    note, card = thread.messages[1:]
    assert places.queries == ["London"]
    assert note.kind == MessageKind.NOTE
    assert note.text == (
        'To: I read "London" as London, United Kingdom (Google city code '
        "/m/04jpl), which covers LHR and LGW. Say if you meant another place "
        "or only some airports."
    )
    assert card.kind == MessageKind.BRIEF_CARD
    assert rows(card.card) == {
        "Kind": "Cash fares on Google Flights, one way",
        "Travelers": "2 adults, 1 child",
        "Acceptable Cabins": "economy, then premium economy",
        "From": "DEN, leaving no earlier than 2027-05-04",
        "To": "London, United Kingdom (Google city code /m/04jpl: LHR, LGW), "
        "arriving by 2027-05-06",
        "Cash Limit": "$2,400 for all Travelers; fares over it are flagged, not dropped",
        "Max stops": "any",
        "Airlines": "any",
        "Connecting airports to avoid": "none",
        "Searches": "each departure date once a day: 6 searches, 30 of the 400 "
        "credits a day Cash Briefs share",
        "Preferences": "none",
    }
    assert thread.title == "DEN to London, United Kingdom by 2027-05-06 (cash)"


def test_an_approved_cash_brief_runs_but_makes_no_award_searches():
    schedules = FakeSchedules(on=False)
    award_source = FakeAwardSource()
    engine = make_engine(
        FakeModel([reply("cash", *CASH_VALUES)]), schedules=schedules, award_source=award_source
    )
    thread_id = engine.start_thread(owner_id="planner-1", prompt=CASH_PROMPT)

    engine.approve_thread(thread_id, 1)

    approved = engine.thread(thread_id).messages[-1]
    assert approved.kind == MessageKind.APPROVED
    assert approved.text == (
        "Version 1 approved. Its cash searches use 30 of the 400 credits a "
        "day Cash Briefs share."
    )
    assert isinstance(engine.running_brief(thread_id), CashBrief)
    assert engine.running_brief_ids() == [thread_id]
    assert schedules.on is True
    engine.pick_searches()
    engine.run_due_searches()
    engine.build_proposals()
    assert award_source.searches == []


def test_an_unclear_request_is_asked_about_and_the_answer_reads_the_first_message_too():
    model = FakeModel(
        [
            reply("unclear"),
            reply("cash", *CASH_VALUES),
        ]
    )
    engine = make_engine(model)
    first = CASH_PROMPT.replace("Cash fares for", "Flights for")

    thread_id = engine.start_thread(owner_id="planner-1", prompt=first)

    question = engine.thread(thread_id).messages[-1]
    assert question.kind == MessageKind.QUESTION
    assert question.text == (
        "Is this for award seats paid with points, or for cash fares?"
    )
    engine.say(thread_id, "Cash fares")
    # The second read covers both messages, so nothing said first is lost.
    assert first in model.prompts[1] and "Cash fares" in model.prompts[1]
    card = engine.thread(thread_id).messages[-1]
    assert card.kind == MessageKind.BRIEF_CARD
    assert rows(card.card)["Travelers"] == "2 adults, 1 child"


def test_a_reply_that_names_no_kind_is_asked_about():
    engine = make_engine(FakeModel([reply(None, *CASH_VALUES)]))

    thread_id = engine.start_thread(owner_id="planner-1", prompt=CASH_PROMPT)

    [question] = engine.thread(thread_id).messages[1:]
    assert [ask.field for ask in question.asks] == ["kind"]


def test_an_award_request_still_makes_an_award_brief():
    model = FakeModel(
        [
            reply(
                "award",
                {"field": "booking_groups", "groups": [{"travelers": ["Gus"]}], "quote": "Gus"},
                {"field": "card_programs", "travelers": "all", "value": ["Chase"], "quote": "Chase"},
                {"field": "acceptable_cabins", "travelers": "all", "value": ["business"], "quote": "business"},
                {"field": "origin", "value": "BOS", "quote": "BOS"},
                {"field": "destination", "value": "HND", "quote": "HND"},
                {"field": "leave_no_earlier_than", "value": "2027-05-02", "quote": "May 2 2027"},
                {"field": "arrive_by", "value": "2027-05-04", "quote": "by May 4"},
                {"field": "points_limit", "cabin": "business", "value": 90000, "quote": "90k points"},
                {"field": "cash_limit", "value": 400, "quote": "$400"},
            )
        ]
    )
    engine = make_engine(model)

    thread_id = engine.start_thread(
        owner_id="planner-1",
        prompt="Award seats for Gus, Chase, business, BOS to HND May 2 2027 "
        "arriving by May 4, 90k points, $400",
    )
    engine.approve_thread(thread_id, 1)

    brief = engine.running_brief(thread_id)
    assert isinstance(brief, Brief)
    assert brief.booking_groups == (
        BookingGroup(("Gus",), brief.booking_groups[0].card_programs, brief.booking_groups[0].acceptable_cabins),
    )
    assert "award" in model.prompts[0] and "cash" in model.prompts[0]


def test_missing_cash_values_are_asked_for_not_guessed():
    model = FakeModel(
        [
            reply(
                "cash",
                {"field": "origin", "airports": ["DEN"], "quote": "from DEN"},
                vague=({"field": "cash_limit", "words": "cheap"},),
            ),
            "When, who, where to, which cabins and how much?",
        ]
    )
    engine = make_engine(model)

    thread_id = engine.start_thread(owner_id="planner-1", prompt="Cheap cash fares from DEN")

    question = engine.thread(thread_id).messages[-1]
    assert question.kind == MessageKind.QUESTION
    assert [(a.field, a.vague_words) for a in question.asks] == [
        ("leave_no_earlier_than", ""),
        ("destination", ""),
        ("arrive_by", ""),
        ("travelers", ""),
        ("acceptable_cabins", ""),
        ("cash_limit", "cheap"),
    ]


def test_a_city_the_lookup_cant_find_is_asked_about():
    model = FakeModel([reply("cash", *CASH_VALUES), "Which airports for London?"])
    engine = make_engine(model, places=FakePlaces({}))

    thread_id = engine.start_thread(owner_id="planner-1", prompt=CASH_PROMPT)

    note, question = engine.thread(thread_id).messages[1:]
    assert note.text == 'I couldn\'t find "London" on Google Flights.'
    assert [(a.field, a.about) for a in question.asks] == [("destination", "London")]


def test_when_the_place_lookup_fails_the_city_is_asked_about():
    places = FakePlaces({"London": LONDON})
    places.failing = True
    model = FakeModel([reply("cash", *CASH_VALUES), "Which airports for London?"])
    engine = make_engine(model, places=places)

    thread_id = engine.start_thread(owner_id="planner-1", prompt=CASH_PROMPT)

    note, question = engine.thread(thread_id).messages[1:]
    assert note.text == (
        'I couldn\'t look up "London" on Google Flights just now. Name its '
        "airports, or say it again later."
    )
    assert [(a.field, a.about) for a in question.asks] == [("destination", "London")]


def test_approval_over_the_allowance_is_refused_with_the_suggestions():
    wide = [dict(v) for v in CASH_VALUES]
    wide[3] = {"field": "arrive_by", "value": "2027-06-22", "quote": "there by June 22"}
    engine = make_engine(FakeModel([reply("cash", *wide)]))
    thread_id = engine.start_thread(
        owner_id="planner-1", prompt=CASH_PROMPT.replace("May 6", "June 22")
    )

    engine.approve_thread(thread_id, 1)

    refused = engine.thread(thread_id).messages[-1]
    assert refused.kind == MessageKind.NOT_APPROVED
    assert refused.reasons == (
        "This Brief needs 500 credits a day (100 searches: 50 departure dates "
        "x 2 cabins x 1 route, 5 credits each). Cash Briefs share 400 credits "
        "a day.",
        "To fit, narrow the window to 40 departure dates: 400 credits a day.",
        "To fit, drop premium economy: 250 credits a day.",
        "To fit, search every other day: 250 credits a day.",
    )
    assert engine.running_brief_ids() == []


def test_approval_is_refused_when_another_running_cash_brief_leaves_too_little():
    wide = [dict(v) for v in CASH_VALUES]
    wide[3] = {"field": "arrive_by", "value": "2027-06-10", "quote": "there by June 10"}
    model = FakeModel([reply("cash", *wide), reply("cash", *CASH_VALUES)])
    engine = make_engine(model)
    first = engine.start_thread(owner_id="planner-1", prompt=CASH_PROMPT.replace("May 6", "June 10"))
    engine.approve_thread(first, 1)  # 380 credits a day

    second = engine.start_thread(owner_id="planner-1", prompt=CASH_PROMPT)
    engine.approve_thread(second, 1)

    refused = engine.thread(second).messages[-1]
    assert refused.kind == MessageKind.NOT_APPROVED
    assert refused.reasons[0].endswith(
        "and the other running Cash Briefs use 380, leaving 20."
    )
    assert engine.running_brief_ids() == [first]


def test_every_other_day_is_read_from_the_planner_and_shown_on_the_card():
    values = (*CASH_VALUES, {"field": "every_other_day", "value": True, "quote": "every other day"})
    engine = make_engine(FakeModel([reply("cash", *values)]))

    thread_id = engine.start_thread(
        owner_id="planner-1", prompt=CASH_PROMPT + ", search every other day"
    )

    card = engine.thread(thread_id).messages[-1]
    assert rows(card.card)["Searches"] == (
        "each departure date every other day: 4 searches, 20 of the 400 "
        "credits a day Cash Briefs share"
    )


def test_the_optional_filters_are_read_and_shown_on_the_card():
    values = (
        *CASH_VALUES,
        {"field": "max_stops", "value": 0, "quote": "nonstop"},
        {"field": "airlines", "value": ["Star Alliance", "zz"], "quote": "Star Alliance or ZZ"},
        {"field": "avoid_connections", "value": ["ord"], "quote": "not through ORD"},
        {"field": "preferences", "value": ["mornings"], "quote": "mornings"},
    )
    engine = make_engine(FakeModel([reply("cash", *values)]))

    thread_id = engine.start_thread(
        owner_id="planner-1",
        prompt=CASH_PROMPT + ", nonstop, Star Alliance or ZZ, not through ORD, mornings",
    )
    engine.approve_thread(thread_id, 1)

    brief = engine.running_brief(thread_id)
    assert (brief.max_stops, brief.airlines, brief.avoid_connections, brief.preferences) == (
        0,
        ("STAR_ALLIANCE", "ZZ"),
        ("ORD",),
        ("mornings",),
    )
    card = rows(engine.thread(thread_id).messages[-2].card)
    assert card["Max stops"] == "nonstop only"
    assert card["Airlines"] == "STAR_ALLIANCE, ZZ"
    assert card["Connecting airports to avoid"] == "ORD"


def test_a_number_of_travelers_the_planner_never_gave_is_refused():
    values = [dict(v) for v in CASH_VALUES]
    values[4] = {"field": "travelers", "adults": 2, "quote": "cash fares"}
    engine = make_engine(FakeModel([reply("cash", *values), "How many are flying?"]))

    thread_id = engine.start_thread(owner_id="planner-1", prompt=CASH_PROMPT)

    question = engine.thread(thread_id).messages[-1]
    assert [a.field for a in question.asks] == ["travelers"]


NO_LIMIT_PROMPT = CASH_PROMPT.removesuffix(", under $2,400 total")


def test_a_cash_brief_without_a_cash_limit_gets_a_card_and_can_be_approved():
    values = CASH_VALUES[:-1]
    engine = make_engine(FakeModel([reply("cash", *values)]), schedules=FakeSchedules(on=False))

    thread_id = engine.start_thread(owner_id="planner-1", prompt=NO_LIMIT_PROMPT)

    card = engine.thread(thread_id).messages[-1]
    assert card.kind == MessageKind.BRIEF_CARD
    assert rows(card.card)["Cash Limit"] == "none"
    engine.approve_thread(thread_id, 1)
    assert engine.thread(thread_id).messages[-1].kind == MessageKind.APPROVED
    assert engine.running_brief(thread_id).cash_limit_usd is None


def test_a_vague_hint_at_a_cash_limit_is_asked_about_once():
    model = FakeModel(
        [
            reply("cash", *CASH_VALUES[:-1], vague=({"field": "cash_limit", "words": "cheap"},)),
            "What's the most you'd pay?",
            reply(None),
        ]
    )
    engine = make_engine(model)
    thread_id = engine.start_thread(owner_id="planner-1", prompt="Cheap " + NO_LIMIT_PROMPT)

    question = engine.thread(thread_id).messages[-1]
    assert [(a.field, a.vague_words) for a in question.asks] == [("cash_limit", "cheap")]
    assert '"no limit"' in model.prompts[1]  # the code's wording the model phrases

    engine.say(thread_id, "Just find me the cheapest")

    card = engine.thread(thread_id).messages[-1]
    assert card.kind == MessageKind.BRIEF_CARD
    assert rows(card.card)["Cash Limit"] == "none"


def test_no_limit_after_a_cash_limit_was_given_clears_it():
    model = FakeModel(
        [
            reply("cash", *CASH_VALUES),
            reply(None, {"field": "cash_limit", "value": None, "quote": "no limit"}),
        ]
    )
    engine = make_engine(model)
    thread_id = engine.start_thread(owner_id="planner-1", prompt=CASH_PROMPT)

    engine.say(thread_id, "Actually, no limit")

    card = engine.thread(thread_id).messages[-1]
    assert card.kind == MessageKind.BRIEF_CARD
    assert "version 2" in card.text
    assert rows(card.card)["Cash Limit"] == "none"


def test_a_cash_limit_is_only_taken_away_when_the_planner_says_no_limit():
    model = FakeModel(
        [
            reply("cash", *CASH_VALUES),
            reply(None, {"field": "cash_limit", "value": None, "quote": "nonstop"}),
        ]
    )
    engine = make_engine(model)
    thread_id = engine.start_thread(owner_id="planner-1", prompt=CASH_PROMPT)

    engine.say(thread_id, "Is it nonstop?")

    engine.approve_thread(thread_id, 1)
    assert engine.running_brief(thread_id).cash_limit_usd == 2400
