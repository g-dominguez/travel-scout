"""The chat thread at the Engine seam: the Planner writes and approves a Brief
the way the chat API calls the Engine, with a fake model replaying recorded,
made-up replies. Code, not the model, decides what is still missing."""

import logging
import json
from datetime import datetime, timezone

from travel_scout.brief import Cabin
from travel_scout.chat import MessageKind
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
from travel_scout.ports import ModelError

from briefs import europe_brief

NOW = datetime(2027, 2, 1, 12, tzinfo=timezone.utc)


def make_engine(model: FakeModel, award_source: FakeAwardSource | None = None) -> Engine:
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
    )


def extracted(*values: dict, vague: tuple[dict, ...] = ()) -> str:
    """A recorded extraction reply from the model for an award Brief. Its
    kind matters only while the thread's kind isn't known yet."""
    return json.dumps({"kind": "award", "values": list(values), "vague": list(vague)})


def asks(message) -> list[tuple[str, str]]:
    return [(ask.field, ask.about) for ask in message.asks]


def test_a_vague_prompt_gets_a_question_for_every_required_value_not_a_guess():
    model = FakeModel(
        [
            extracted(vague=({"field": "points_limit", "words": "a good deal"},)),
            "Happy to help. Who's flying, and how do they book together?",
        ]
    )
    award_source = FakeAwardSource()
    engine = make_engine(model, award_source)

    thread_id = engine.start_thread(owner_id="planner-1", prompt="Find us a good deal")

    thread = engine.thread(thread_id)
    prompt, question = thread.messages
    assert prompt.kind == MessageKind.PLANNER
    assert prompt.text == "Find us a good deal"
    assert question.kind == MessageKind.QUESTION
    assert question.text == "Happy to help. Who's flying, and how do they book together?"
    assert asks(question) == [
        ("booking_groups", ""),
        ("origin", ""),
        ("leave_no_earlier_than", ""),
        ("destination", ""),
        ("arrive_by", ""),
        ("cash_limit", ""),
    ]
    assert engine.running_brief_ids() == []
    engine.run_due_searches()
    assert award_source.searches == []


def test_a_value_the_model_guesses_from_vague_words_is_refused_and_asked_for():
    model = FakeModel(
        [
            extracted(
                {"field": "cash_limit", "value": 2000, "quote": "a good deal"},
                {"field": "origin", "value": "NCE", "quote": "from Paris"},
                vague=({"field": "cash_limit", "words": "a good deal"},),
            ),
            "Where are you starting, and what cash total works?",
        ]
    )
    engine = make_engine(model)

    thread_id = engine.start_thread(
        owner_id="planner-1", prompt="Nice to LA, a good deal please"
    )

    question = engine.thread(thread_id).messages[-1]
    assert ("origin", "") in asks(question)
    [cash] = [ask for ask in question.asks if ask.field == "cash_limit"]
    assert cash.vague_words == "a good deal"


class ScriptedModel(FakeModel):
    """Replays replies in order; a ModelError in the list fails that call."""

    def respond(self, prompt: str) -> str:
        reply = super().respond(prompt)
        if isinstance(reply, ModelError):
            raise reply
        return reply


def test_when_the_model_cant_phrase_the_question_code_asks_in_its_own_words(caplog):
    model = ScriptedModel(
        [
            extracted(
                {"field": "booking_groups", "groups": [{"travelers": ["Gus"]}], "quote": "Just me, Gus"},
                {"field": "origin", "value": "BOS", "quote": "Boston"},
                {"field": "destination", "value": "HND", "quote": "Tokyo"},
                {"field": "leave_no_earlier_than", "value": "2027-03-02", "quote": "March 2"},
                {"field": "arrive_by", "value": "2027-03-04", "quote": "March 4"},
                {"field": "card_programs", "travelers": ["Gus"], "value": ["Chase"], "quote": "Chase"},
            ),
            ModelError("made-up outage"),
        ]
    )
    engine = make_engine(model)

    thread_id = engine.start_thread(
        owner_id="planner-1",
        prompt="Just me, Gus, Boston to Tokyo, March 2 to March 4. I have Chase.",
    )

    question = engine.thread(thread_id).messages[-1]
    assert asks(question) == [("acceptable_cabins", "Gus"), ("cash_limit", "")]
    assert question.text == (
        "A few things before I can write the Brief:\n"
        "- Which cabins will Gus fly in, in order of preference?\n"
        "- What's the most cash for all Travelers together, covering taxes, "
        "fees and getting to and from the flights?"
    )
    assert "made-up outage" in caplog.text


def test_when_the_model_cant_read_a_message_nothing_changes_and_the_planner_is_told(caplog):
    model = ScriptedModel(
        [ModelError("Bedrock refused the call (AccessDeniedException)."), "not JSON at all"]
    )
    engine = make_engine(model)

    with caplog.at_level(logging.WARNING):
        thread_id = engine.start_thread(owner_id="planner-1", prompt="From Nice")
        engine.say(thread_id, "To LA")

    kinds = [(m.kind, m.text) for m in engine.thread(thread_id).messages]
    assert kinds == [
        (MessageKind.PLANNER, "From Nice"),
        (
            MessageKind.NOTE,
            "Travel Scout couldn't reach the model just now, so that message "
            "wasn't read. Please send it again.",
        ),
        (MessageKind.PLANNER, "To LA"),
        (MessageKind.NOTE, "Travel Scout couldn't read that just now. Please send it again."),
    ]
    logged = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(logged) == 2
    assert "AccessDeniedException" in logged[0].getMessage()
    text = caplog.text
    # Never the Planner's words or the model's reply.
    assert "From Nice" not in text and "To LA" not in text
    assert "not JSON at all" not in text


# The Europe prompt from the grilling session (PROJECT_SUMMARY.md), then the
# Planner's answers. Names and values are the made-up ones in tests/briefs.py.
EUROPE_PROMPT = (
    "six of us, Nice to LA by July 19, premium economy, some will fly economy"
)
EUROPE_GROUPS = (
    "Three couples. Ana & Ben have Chase and Amex and want premium economy, "
    "economy is OK. Cleo & Dev have Capital One, premium economy only. "
    "Eli & Fay have Amex and fly economy."
)
EUROPE_LIMITS = (
    "We can leave Nice no earlier than July 17. Up to 60k points a seat in "
    "premium economy, could stretch 10k; 35k in economy. $2,500 cash for "
    "everyone, stretch $300. We could start from CDG, FCO or MXP (European "
    "hubs reachable from Nice) and land at JFK, EWR or SFO (US hubs with a "
    "same-day connection to LAX). No red-eyes."
)


def europe_replies() -> list[str]:
    """Recorded, made-up model replies for the Europe thread, in call order."""
    return [
        extracted(
            {"field": "origin", "value": "NCE", "quote": "Nice"},
            {"field": "destination", "value": "LAX", "quote": "LA"},
            {"field": "arrive_by", "value": "2027-07-19", "quote": "by July 19"},
            vague=(
                {"field": "acceptable_cabins", "words": "premium economy, some will fly economy"},
            ),
        ),
        "Who are the six, how do they book together, and when can you leave Nice? "
        "Also the most cash for everyone together?",
        extracted(
            {
                "field": "booking_groups",
                "groups": [
                    {"travelers": ["Ana", "Ben"]},
                    {"travelers": ["Cleo", "Dev"]},
                    {"travelers": ["Eli", "Fay"]},
                ],
                "quote": "Three couples",
            },
            {"field": "card_programs", "travelers": ["Ana", "Ben"], "value": ["Chase", "Amex"], "quote": "Ana & Ben have Chase and Amex"},
            {"field": "acceptable_cabins", "travelers": ["Ana", "Ben"], "value": ["premium economy", "economy"], "quote": "want premium economy, economy is OK"},
            {"field": "card_programs", "travelers": ["Cleo"], "value": ["Capital One"], "quote": "Cleo & Dev have Capital One"},
            {"field": "acceptable_cabins", "travelers": ["Dev"], "value": ["premium economy"], "quote": "premium economy only"},
            {"field": "card_programs", "travelers": ["Eli", "Fay"], "value": ["Amex"], "quote": "Eli & Fay have Amex"},
            {"field": "acceptable_cabins", "travelers": ["Eli", "Fay"], "value": ["economy"], "quote": "fly economy"},
        ),
        "Thanks. When can you leave, what are your points limits, and the cash total?",
        extracted(
            {"field": "leave_no_earlier_than", "value": "2027-07-17", "quote": "no earlier than July 17"},
            {"field": "points_limit", "cabin": "premium economy", "value": 60000, "quote": "60k points a seat in premium economy"},
            {"field": "points_stretch_up_to", "cabin": "premium economy", "value": 70000, "quote": "could stretch 10k"},
            {"field": "points_limit", "cabin": "economy", "value": 35000, "quote": "35k in economy"},
            {"field": "cash_limit", "value": 2500, "quote": "$2,500 cash for everyone"},
            {"field": "cash_stretch_up_to", "value": 2800, "quote": "stretch $300"},
            {"field": "origin_reach", "description": "European hubs reachable from Nice", "airports": ["CDG", "FCO", "MXP"], "quote": "start from CDG, FCO or MXP"},
            {"field": "destination_reach", "description": "US hubs with a same-day connection to LAX", "airports": ["JFK", "EWR", "SFO"], "quote": "land at JFK, EWR or SFO"},
            {"field": "preferences", "value": ["no red-eyes"], "quote": "No red-eyes"},
        ),
    ]


def europe_thread(engine: Engine) -> str:
    thread_id = engine.start_thread(owner_id="planner-1", prompt=EUROPE_PROMPT)
    engine.say(thread_id, EUROPE_GROUPS)
    engine.say(thread_id, EUROPE_LIMITS)
    return thread_id


def test_the_grill_asks_each_booking_groups_cabins_and_cards_and_each_cabins_points_limit():
    model = FakeModel(
        [
            extracted(
                {"field": "booking_groups", "groups": [{"travelers": ["Ana", "Ben"]}, {"travelers": ["Cleo"]}], "quote": "Ana & Ben, and Cleo"},
                {"field": "acceptable_cabins", "travelers": ["Cleo"], "value": ["business"], "quote": "Cleo flies business"},
            ),
            "Some questions.",
        ]
    )
    engine = make_engine(model)

    thread_id = engine.start_thread(
        owner_id="planner-1", prompt="Ana & Ben, and Cleo. Cleo flies business."
    )

    assert asks(engine.thread(thread_id).messages[-1]) == [
        ("origin", ""),
        ("leave_no_earlier_than", ""),
        ("destination", ""),
        ("arrive_by", ""),
        ("acceptable_cabins", "Ana & Ben"),
        ("card_programs", "Ana & Ben"),
        ("card_programs", "Cleo"),
        ("points_limit", "business"),
        ("cash_limit", ""),
    ]


def test_the_europe_prompt_reaches_an_approved_brief_through_the_chat():
    engine = make_engine(FakeModel(europe_replies()))

    thread_id = europe_thread(engine)

    thread = engine.thread(thread_id)
    first_question = thread.messages[1]
    assert asks(first_question) == [
        ("booking_groups", ""),
        ("leave_no_earlier_than", ""),
        ("cash_limit", ""),
    ]
    second_question = thread.messages[3]
    assert asks(second_question) == [
        ("leave_no_earlier_than", ""),
        ("points_limit", "economy"),
        ("points_limit", "premium economy"),
        ("cash_limit", ""),
    ]
    card = thread.messages[-1]
    assert card.kind == MessageKind.BRIEF_CARD
    assert card.card.version == 1
    assert thread.status.value == "waiting for approval"
    assert engine.running_brief_ids() == []

    engine.approve_thread(thread_id, version=1)

    assert engine.running_brief_ids() == [thread_id]
    assert engine.thread(thread_id).messages[-1].kind == MessageKind.APPROVED
    assert engine.running_brief(thread_id) == europe_brief()


def test_the_brief_card_shows_every_exact_value():
    engine = make_engine(FakeModel(europe_replies()))

    thread_id = europe_thread(engine)

    card = engine.thread(thread_id).messages[-1].card
    assert [(row.label, row.value) for row in card.rows] == [
        ("Booking Group 1", "Ana & Ben; cards: Amex, Chase; cabins: premium economy, then economy"),
        ("Booking Group 2", "Cleo & Dev; cards: Capital One; cabins: premium economy"),
        ("Booking Group 3", "Eli & Fay; cards: Amex; cabins: economy"),
        ("From", "NCE, leaving no earlier than 2027-07-17"),
        ("To", "LAX, arriving by 2027-07-19"),
        ("Points Limit, economy", "35,000 points per seat"),
        ("Points Limit, premium economy", "60,000 points per seat, Stretch up to 70,000"),
        ("Cash Limit", "$2,500 for all Travelers, Stretch up to $2,800"),
        ("Reach at the start", "European hubs reachable from Nice: CDG, FCO, MXP"),
        ("Reach at the destination", "US hubs with a same-day connection to LAX: EWR, JFK, SFO"),
        ("Preferences", "no red-eyes"),
    ]


SOLO_PROMPT = (
    "Just me, Gus, Boston to Tokyo, leaving March 4, arriving by March 6. "
    "Chase points, business only, 90k a seat, $400 cash."
)


def solo_replies(arrive_by: str = "2027-03-06") -> list[str]:
    """The model's reading of SOLO_PROMPT. Made up; `arrive_by` may differ from
    the prompt's words to stand for a misreading code can't catch."""
    return [
        extracted(
            {"field": "booking_groups", "groups": [{"travelers": ["Gus"]}], "quote": "Just me, Gus"},
            {"field": "origin", "value": "BOS", "quote": "Boston"},
            {"field": "destination", "value": "HND", "quote": "Tokyo"},
            {"field": "leave_no_earlier_than", "value": "2027-03-04", "quote": "leaving March 4"},
            {"field": "arrive_by", "value": arrive_by, "quote": "arriving by March 6"},
            {"field": "card_programs", "travelers": "all", "value": ["Chase"], "quote": "Chase points"},
            {"field": "acceptable_cabins", "travelers": "all", "value": ["business"], "quote": "business only"},
            {"field": "points_limit", "cabin": "business", "value": 90000, "quote": "90k a seat"},
            {"field": "cash_limit", "value": 400, "quote": "$400 cash"},
        )
    ]


def test_approve_is_refused_with_the_briefs_own_reasons_and_nothing_runs():
    engine = make_engine(FakeModel(solo_replies(arrive_by="2027-03-02")))
    thread_id = engine.start_thread(owner_id="planner-1", prompt=SOLO_PROMPT)

    engine.approve_thread(thread_id, version=1)

    refusal = engine.thread(thread_id).messages[-1]
    assert refusal.kind == MessageKind.NOT_APPROVED
    assert refusal.reasons == (
        '"arrive by" (2027-03-02) is before "leave no earlier than" (2027-03-04)',
    )
    assert engine.running_brief_ids() == []
    assert engine.thread(thread_id).status.value == "waiting for approval"


def test_changing_an_approved_brief_is_a_new_version_that_runs_only_once_approved():
    model = FakeModel(
        europe_replies()
        + [extracted({"field": "cash_limit", "value": 3000, "quote": "$3,000"})]
    )
    engine = make_engine(model)
    thread_id = europe_thread(engine)
    engine.approve_thread(thread_id, version=1)

    engine.say(thread_id, "Make the cash limit $3,000")

    thread = engine.thread(thread_id)
    card = thread.messages[-1]
    assert card.card.version == 2
    assert ("Cash Limit", "$3,000 for all Travelers, Stretch up to $3,300") in [
        (row.label, row.value) for row in card.card.rows
    ]
    assert (thread.approved_version, thread.pending_version) == (1, 2)
    assert engine.running_brief(thread_id).cash_limit.usd == 2_500

    engine.approve_thread(thread_id, version=2)

    assert engine.running_brief(thread_id).cash_limit.usd == 3_000
    thread = engine.thread(thread_id)
    assert (thread.approved_version, thread.pending_version) == (2, None)


def test_only_the_latest_card_can_be_approved():
    model = FakeModel(
        europe_replies()
        + [extracted({"field": "cash_limit", "value": 3000, "quote": "$3,000"})]
    )
    engine = make_engine(model)
    thread_id = europe_thread(engine)
    engine.say(thread_id, "Make the cash limit $3,000")

    engine.approve_thread(thread_id, version=1)

    assert engine.running_brief_ids() == []
    assert engine.thread(thread_id).messages[-1].text == (
        "Version 1 isn't the latest card. Approve the latest one."
    )


def test_a_message_that_changes_nothing_adds_no_version():
    model = FakeModel(europe_replies() + [extracted()])
    engine = make_engine(model)
    thread_id = europe_thread(engine)

    engine.say(thread_id, "Looks right")

    thread = engine.thread(thread_id)
    assert thread.messages[-1].kind == MessageKind.NOTE
    assert thread.pending_version == 1


def test_each_thread_shows_its_briefs_even_share_of_the_daily_call_budget():
    engine = make_engine(FakeModel(europe_replies() + solo_replies()))
    europe = europe_thread(engine)
    solo = engine.start_thread(owner_id="planner-1", prompt=SOLO_PROMPT)

    assert engine.thread(europe).calls_a_day == 0  # nothing runs before approval
    engine.approve_thread(europe, version=1)
    assert engine.thread(europe).calls_a_day == 600
    engine.approve_thread(solo, version=1)
    engine.run_due_searches()

    for thread_id in (europe, solo):
        thread = engine.thread(thread_id)
        assert (thread.calls_a_day, thread.calls_used_today) == (300, 1)
    assert engine.thread(solo).messages[-1].text == (
        "Version 1 approved. Searches start on the next run, within this "
        "Brief's share of 300 calls a day."
    )


def test_an_ended_brief_takes_no_more_changes():
    model = FakeModel(europe_replies())
    engine = make_engine(model)
    thread_id = europe_thread(engine)
    engine.approve_thread(thread_id, version=1)
    engine.booked(thread_id)
    calls_before = len(model.prompts)

    engine.say(thread_id, "Make the cash limit $3,000")

    thread = engine.thread(thread_id)
    assert len(model.prompts) == calls_before
    assert thread.status.value == "ended"
    assert thread.calls_a_day == 0
    assert thread.messages[-1].text == (
        "This Brief has ended (booked). Start a new thread for a new Brief."
    )


def test_the_planners_threads_come_newest_first_with_their_titles():
    engine = make_engine(FakeModel(europe_replies() + solo_replies()))
    europe = europe_thread(engine)
    solo = engine.start_thread(owner_id="planner-1", prompt=SOLO_PROMPT)

    assert [(t.thread_id, t.title) for t in engine.threads("planner-1")] == [
        (solo, "BOS to HND by 2027-03-06"),
        (europe, "NCE to LAX by 2027-07-19"),
    ]
    assert engine.threads("someone-else") == []


# The two-hubs message the Planner wrote live, word for word. The European hub
# is where the award flight may start (a Reach at the start); flying into
# another US hub and connecting to LA is a Reach at the destination.
HUBS_MESSAGE = (
    "I need to find rewards seats for 6 to LAX by 7/19/27. On 7/17 our trip is "
    "ending in Nice, France but rewards seats in premium are limited and "
    "expensive so we're willing to extend the trip by up to 2 days if there are "
    "options for premium for 60k-70 per seat from another European hub. As a "
    "backup option, we're willing to fly into another US hub and connect to LA."
)
HUBS_DETAILS = (
    "Three couples: Ana & Ben, Cleo & Dev, Eli & Fay. We all have Amex. "
    "Premium economy only, 60k points a seat, $2,500 cash for everyone."
)
EUROPE_HUBS = ["LHR", "CDG", "AMS", "FRA", "MAD"]
US_HUBS = ["JFK", "ORD", "SFO", "DFW"]


def hubs_reading(origin_reach: dict, destination_reach: dict | None, vague=()) -> str:
    """A made-up reading of HUBS_MESSAGE with the given Reach entries."""
    values = [
        {"field": "origin", "value": "NCE", "quote": "Nice, France"},
        {"field": "destination", "value": "LAX", "quote": "LAX"},
        {"field": "leave_no_earlier_than", "value": "2027-07-17", "quote": "On 7/17"},
        {"field": "arrive_by", "value": "2027-07-19", "quote": "by 7/19/27"},
        {"field": "origin_reach", **origin_reach},
    ]
    if destination_reach is not None:
        values.append({"field": "destination_reach", **destination_reach})
    return extracted(*values, vague=tuple(vague))


def hubs_details_reading() -> str:
    return extracted(
        {
            "field": "booking_groups",
            "groups": [
                {"travelers": ["Ana", "Ben"]},
                {"travelers": ["Cleo", "Dev"]},
                {"travelers": ["Eli", "Fay"]},
            ],
            "quote": "Three couples: Ana & Ben, Cleo & Dev, Eli & Fay",
        },
        {"field": "card_programs", "travelers": "all", "value": ["Amex"], "quote": "We all have Amex"},
        {"field": "acceptable_cabins", "travelers": "all", "value": ["premium economy"], "quote": "Premium economy only"},
        {"field": "points_limit", "cabin": "premium economy", "value": 60000, "quote": "60k points a seat"},
        {"field": "cash_limit", "value": 2500, "quote": "$2,500 cash for everyone"},
    )


PROPOSED_HUBS = hubs_reading(
    {
        "description": "another European hub",
        "airports": EUROPE_HUBS,
        "quote": "from another European hub",
    },
    {
        "description": "another US hub",
        "airports": US_HUBS,
        "quote": "fly into another US hub and connect to LA",
    },
)


def hubs_thread(engine: Engine) -> str:
    thread_id = engine.start_thread(owner_id="planner-1", prompt=HUBS_MESSAGE)
    engine.say(thread_id, HUBS_DETAILS)
    return thread_id


def reach_rows(card) -> list[tuple[str, str]]:
    return [(r.label, r.value) for r in card.rows if r.label.startswith("Reach")]


def test_hubs_in_plain_words_become_reach_airports_the_planner_sees_before_approving():
    engine = make_engine(FakeModel([PROPOSED_HUBS, "Who's flying?", hubs_details_reading()]))

    thread_id = hubs_thread(engine)

    messages = engine.thread(thread_id).messages
    assert [(m.kind, m.text) for m in messages[1:3]] == [
        (
            MessageKind.NOTE,
            'Reach at the start: I read "another European hub" as AMS, CDG, '
            "FRA, LHR, MAD. Say if you'd add or remove any.",
        ),
        (
            MessageKind.NOTE,
            'Reach at the destination: I read "another US hub" as DFW, JFK, '
            "ORD, SFO. Say if you'd add or remove any.",
        ),
    ]
    assert messages[3].kind == MessageKind.QUESTION
    card = messages[-1]
    assert card.kind == MessageKind.BRIEF_CARD
    assert reach_rows(card.card) == [
        ("Reach at the start", "another European hub: AMS, CDG, FRA, LHR, MAD"),
        ("Reach at the destination", "another US hub: DFW, JFK, ORD, SFO"),
    ]
    assert engine.running_brief_ids() == []

    engine.approve_thread(thread_id, version=1)

    brief = engine.running_brief(thread_id)
    assert (brief.origin, brief.destination) == ("NCE", "LAX")
    assert brief.origin_airports == {"NCE", "AMS", "CDG", "FRA", "LHR", "MAD"}
    assert brief.destination_airports == {"LAX", "DFW", "JFK", "ORD", "SFO"}


def test_hub_words_without_usable_airports_get_a_question_not_a_silent_drop(caplog):
    model = FakeModel(
        [
            hubs_reading(
                {"description": "another European hub", "airports": [], "quote": "another European hub"},
                None,
                vague=({"field": "destination_reach", "words": "another US hub"},),
            ),
            "",  # the model words no question; code asks in its own words
        ]
    )
    engine = make_engine(model)

    with caplog.at_level(logging.WARNING):
        thread_id = engine.start_thread(owner_id="planner-1", prompt=HUBS_MESSAGE)

    question = engine.thread(thread_id).messages[-1]
    assert question.kind == MessageKind.QUESTION
    assert ("origin_reach", "another European hub") in asks(question)
    assert ("destination_reach", "another US hub") in asks(question)
    assert '- Which airports count as "another European hub" at the start of the trip?' in question.text
    assert '- Which airports count as "another US hub" at the end of the trip?' in question.text
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert "origin_reach refused: no airports" in warnings
    assert "European" not in caplog.text and "LAX" not in caplog.text


def test_a_reach_with_a_code_that_isnt_an_airport_is_asked_for_again(caplog):
    model = FakeModel(
        [
            hubs_reading(
                {"description": "another European hub", "airports": ["LHR", "Paris"], "quote": "another European hub"},
                {"description": "another US hub", "airports": US_HUBS, "quote": "another US hub"},
            ),
            "",
        ]
    )
    engine = make_engine(model)

    with caplog.at_level(logging.WARNING):
        thread_id = engine.start_thread(owner_id="planner-1", prompt=HUBS_MESSAGE)

    question = engine.thread(thread_id).messages[-1]
    assert ("origin_reach", "another European hub") in asks(question)
    assert "destination_reach" not in [field for field, _ in asks(question)]
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert "origin_reach refused: invalid airport code" in warnings


def test_answering_the_reach_question_or_dropping_the_idea_closes_it():
    model = FakeModel(
        [
            hubs_reading(
                {"description": "another European hub", "airports": [], "quote": "another European hub"},
                None,
                vague=({"field": "destination_reach", "words": "another US hub"},),
            ),
            "Which airports?",
            extracted(
                {"field": "origin_reach", "description": "another European hub", "airports": ["LHR", "CDG", "AMS"], "quote": "London, Paris or Amsterdam"},
                {"field": "destination_reach", "value": "none", "quote": "forget the US hub idea"},
            ),
            "Who's flying?",
        ]
    )
    engine = make_engine(model)
    thread_id = engine.start_thread(owner_id="planner-1", prompt=HUBS_MESSAGE)

    engine.say(thread_id, "London, Paris or Amsterdam, and forget the US hub idea")

    messages = engine.thread(thread_id).messages
    assert messages[-2].text == (
        'Reach at the start: I read "another European hub" as AMS, CDG, LHR. '
        "Say if you'd add or remove any."
    )
    fields = [field for field, _ in asks(messages[-1])]
    assert "origin_reach" not in fields and "destination_reach" not in fields


def test_later_messages_add_and_drop_reach_airports_as_a_new_card_version():
    model = FakeModel(
        [
            PROPOSED_HUBS,
            "Who's flying?",
            hubs_details_reading(),
            extracted(
                {"field": "origin_reach", "add": ["LGW"], "remove": ["MAD"], "quote": "add LGW and drop MAD"},
            ),
        ]
    )
    engine = make_engine(model)
    thread_id = hubs_thread(engine)
    engine.approve_thread(thread_id, version=1)

    engine.say(thread_id, "Please add LGW and drop MAD")

    thread = engine.thread(thread_id)
    note, card = thread.messages[-2:]
    assert note.text == (
        'Reach at the start: I read "another European hub" as AMS, CDG, FRA, '
        "LGW, LHR. Say if you'd add or remove any."
    )
    assert card.card.version == 2
    assert reach_rows(card.card)[0] == (
        "Reach at the start",
        "another European hub: AMS, CDG, FRA, LGW, LHR",
    )
    assert (thread.approved_version, thread.pending_version) == (1, 2)
    assert "MAD" in engine.running_brief(thread_id).origin_reach.airports


def test_the_extraction_prompt_tells_the_model_to_turn_hub_words_into_airports():
    model = FakeModel([PROPOSED_HUBS, "Who's flying?"])
    engine = make_engine(model)

    engine.start_thread(owner_id="planner-1", prompt=HUBS_MESSAGE)

    prompt = model.prompts[0]
    assert "IATA airports" in prompt  # turn hub words into airports
    assert '"add"' in prompt and '"remove"' in prompt


# --- Stretch: how far a limit may bend, read as the top it may bend to -------

PREMIUM_RANGE = "Premium economy for 60k-70 per seat, $2,500 cash, up to $2,800."


def premium_range_thread(engine: Engine) -> str:
    """HUBS_DETAILS read first, then a message giving a range for premium."""
    thread_id = engine.start_thread(owner_id="planner-1", prompt=HUBS_MESSAGE)
    engine.say(thread_id, HUBS_DETAILS)
    engine.say(thread_id, PREMIUM_RANGE)
    return thread_id


def range_replies(*values: dict) -> list[str]:
    """The live HUBS_MESSAGE thread to its first card, then `values` read
    from PREMIUM_RANGE."""
    return [PROPOSED_HUBS, "Who's flying?", hubs_details_reading(), extracted(*values)]


def test_a_range_is_the_limit_with_a_stretch_up_to_its_top():
    # Seen live: "premium for 60k-70 per seat" was stored as a Stretch of
    # 70,000 on top of 60,000, so seats up to 130,000 passed as "stretched".
    engine = make_engine(
        FakeModel(
            range_replies(
                {"field": "points_limit", "cabin": "premium economy", "value": 60000, "quote": "60k-70 per seat"},
                {"field": "points_stretch_up_to", "cabin": "premium economy", "value": 70000, "quote": "60k-70 per seat"},
            )
        )
    )
    thread_id = premium_range_thread(engine)

    card = engine.thread(thread_id).messages[-1].card
    rows = dict((row.label, row.value) for row in card.rows)
    assert rows["Points Limit, premium economy"] == (
        "60,000 points per seat, Stretch up to 70,000"
    )
    engine.approve_thread(thread_id, version=card.version)
    limit = engine.running_brief(thread_id).points_limits[Cabin.PREMIUM_ECONOMY]
    assert (limit.points, limit.stretch) == (60_000, 10_000)


def test_the_extraction_prompt_says_extending_the_trip_up_to_arrive_by_is_no_stretch():
    # Seen live: "to LAX by 7/19 ... On 7/17 our trip is ending ... willing to
    # extend the trip by up to 2 days" became arrive_by 7/19 with a 2-day
    # Stretch, so Proposals landing on 7/21 passed. The 2 days were 7/17-7/19.
    model = FakeModel([PROPOSED_HUBS, "Who's flying?"])
    engine = make_engine(model)

    engine.start_thread(owner_id="planner-1", prompt=HUBS_MESSAGE)

    prompt = " ".join(model.prompts[0].split())
    assert "days past arrive_by" in prompt
    assert (
        '"to LAX by 7/19; our trip ends 7/17, we can extend it by up to 2 days" '
        "is leave_no_earlier_than 7/17 and arrive_by 7/19, with no "
        "arrive_by_stretch_days"
    ) in prompt


def test_the_model_sees_each_stretch_in_the_draft_as_its_top():
    # Seen live: a Stretch stored as 70,000 on top of 60,000 was shown to the
    # model as "points_stretches": 70000, so "60k, up to 70k" read as no change.
    model = FakeModel(
        [
            *range_replies(
                {"field": "points_limit", "cabin": "premium economy", "value": 60000, "quote": "60k-70 per seat"},
                {"field": "points_stretch_up_to", "cabin": "premium economy", "value": 70000, "quote": "60k-70 per seat"},
                {"field": "cash_stretch_up_to", "value": 2800, "quote": "up to $2,800"},
            ),
            extracted(),
        ]
    )
    engine = make_engine(model)
    thread_id = premium_range_thread(engine)

    engine.say(thread_id, "No red-eyes please.")

    draft_line = next(
        line for line in model.prompts[-1].splitlines() if line.startswith("Current draft: ")
    )
    draft = json.loads(draft_line.removeprefix("Current draft: "))
    assert draft["points_stretch_up_to"] == [["premium economy", 70000]]
    assert draft["cash_stretch_up_to"] == 2800
    assert "points_stretches" not in draft and "cash_stretch_usd" not in draft


def test_the_stretch_top_is_read_after_the_limit_whatever_order_the_model_gives():
    engine = make_engine(
        FakeModel(
            range_replies(
                {"field": "points_stretch_up_to", "cabin": "premium economy", "value": 70000, "quote": "60k-70 per seat"},
                {"field": "points_limit", "cabin": "premium economy", "value": 60000, "quote": "60k-70 per seat"},
            )
        )
    )
    thread_id = premium_range_thread(engine)

    rows = dict((r.label, r.value) for r in engine.thread(thread_id).messages[-1].card.rows)
    assert rows["Points Limit, premium economy"] == (
        "60,000 points per seat, Stretch up to 70,000"
    )


def test_a_stretch_top_below_the_limit_is_refused_and_the_planner_is_told():
    engine = make_engine(
        FakeModel(
            range_replies(
                {"field": "points_stretch_up_to", "cabin": "premium economy", "value": 10000, "quote": "60k-70 per seat"},
                {"field": "cash_stretch_up_to", "value": 300, "quote": "up to $2,800"},
            )
        )
    )
    thread_id = premium_range_thread(engine)

    messages = engine.thread(thread_id).messages
    notes = [m.text for m in messages if m.kind == MessageKind.NOTE]
    assert (
        "Stretch on premium economy: I read up to 10,000 points per seat, "
        "which is below its Points Limit of 60,000, so I left the Stretch out. "
        "Say the most you'd pay with the Stretch."
    ) in notes
    assert (
        "Stretch on the Cash Limit: I read up to $300, which is below the "
        "Cash Limit of $2,500, so I left the Stretch out. Say the most you'd "
        "pay with the Stretch."
    ) in notes
    # Nothing else changed, so the card from before stands, with no Stretch.
    assert messages[-1].text == "Nothing in the Brief changed. Its latest card is above."
    [card] = [m.card for m in messages if m.kind == MessageKind.BRIEF_CARD]
    rows = dict((r.label, r.value) for r in card.rows)
    assert rows["Points Limit, premium economy"] == "60,000 points per seat"
    assert rows["Cash Limit"] == "$2,500 for all Travelers"


def test_a_cash_ceiling_is_the_cash_limit_with_a_stretch_up_to_it():
    engine = make_engine(
        FakeModel(
            range_replies(
                {"field": "cash_stretch_up_to", "value": 2800, "quote": "up to $2,800"},
            )
        )
    )
    thread_id = premium_range_thread(engine)

    card = engine.thread(thread_id).messages[-1].card
    rows = dict((r.label, r.value) for r in card.rows)
    assert rows["Cash Limit"] == "$2,500 for all Travelers, Stretch up to $2,800"
    engine.approve_thread(thread_id, version=card.version)
    cash = engine.running_brief(thread_id).cash_limit
    assert (cash.usd, cash.stretch_usd) == (2_500, 300)


def test_the_extraction_prompt_asks_for_the_stretch_as_the_top_of_the_range():
    model = FakeModel([PROPOSED_HUBS, "Who's flying?"])
    engine = make_engine(model)

    engine.start_thread(owner_id="planner-1", prompt=HUBS_MESSAGE)

    prompt = model.prompts[0]
    assert '"points_stretch_up_to"' in prompt and '"cash_stretch_up_to"' in prompt
    assert '"60k-70k" is points_limit 60000 and points_stretch_up_to 70000' in prompt
    assert '"points_stretch"' not in prompt
