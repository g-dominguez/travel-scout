"""The daily search picks at the Engine seam: once a day the model picks each
running Brief's searches, and code checks them against the Reach, the Brief's
dates, the Transfer Partners and the Brief's share of the call budget before
anything runs. The model is faked; its replies are made up."""

import json
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

from travel_scout.brief import Cabin, CardProgram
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
from travel_scout.ports import AwardSearch
from travel_scout.transfer_partners import TransferPartner, TransferPartnerList

from briefs import europe_brief, solo_brief

NOON = datetime(2027, 2, 1, 12, tzinfo=timezone.utc)
PE_AND_Y = frozenset({Cabin.PREMIUM_ECONOMY, Cabin.ECONOMY})


def pick(origin, destination, first, last, programs=()) -> dict:
    return {
        "origin": origin,
        "destination": destination,
        "first_date": first,
        "last_date": last,
        "programs": list(programs),
    }


def reply(*picks: dict) -> str:
    return json.dumps({"searches": list(picks)})


class Setup:
    def __init__(self, replies=(), now: datetime = NOON) -> None:
        self.clock = FakeClock(now)
        self.model = FakeModel(list(replies))
        self.award_source = FakeAwardSource()
        self.engine = Engine(
            award_source=self.award_source,
            positioning_prices=FakePositioningPrices(),
            model=self.model,
            mailer=FakeMailer(),
            clock=self.clock,
            storage=InMemoryStorage(),
            spend_meter=FakeSpendMeter(),
            planner_email="planner@example.com",
            app_url="https://travel-scout.example",
        )
        self.engine.keep_transfer_partners(
            TransferPartnerList(
                partners=(
                    TransferPartner(CardProgram.CHASE, "aeroplan"),
                    TransferPartner(CardProgram.AMEX, "flyingblue"),
                    TransferPartner(CardProgram.CAPITAL_ONE, "virginatlantic"),
                ),
                last_checked=now.date(),
            )
        )

    def running(self, brief) -> str:
        brief_id = self.engine.draft(brief)
        self.engine.approve(brief_id, version=1)
        return brief_id


def test_the_runner_runs_the_searches_the_model_picked():
    setup = Setup(
        [
            reply(
                pick("NCE", "LAX", "2027-07-17", "2027-07-17"),
                pick("CDG", "JFK", "2027-07-17", "2027-07-18", ["aeroplan"]),
            )
        ]
    )
    setup.running(europe_brief())

    setup.engine.pick_searches()
    for _ in range(3):
        setup.engine.run_due_searches()

    nce_lax = AwardSearch("NCE", "LAX", date(2027, 7, 17), date(2027, 7, 17), PE_AND_Y)
    cdg_jfk = AwardSearch(
        "CDG",
        "JFK",
        date(2027, 7, 17),
        date(2027, 7, 18),
        PE_AND_Y,
        programs=frozenset({"aeroplan"}),
    )
    assert setup.award_source.searches == [nce_lax, cdg_jfk, nce_lax]


def test_the_model_is_asked_once_a_day_for_each_running_brief():
    europe_pick = reply(pick("NCE", "LAX", "2027-07-17", "2027-07-19"))
    solo_pick = reply(pick("BOS", "HND", "2027-03-02", "2027-03-04"))
    setup = Setup([europe_pick, solo_pick, europe_pick, solo_pick])
    setup.running(europe_brief())
    setup.running(solo_brief())
    setup.engine.draft(europe_brief())  # never approved, so never asked about

    setup.engine.pick_searches()
    setup.clock.advance(timedelta(hours=6))
    setup.engine.pick_searches()  # same UTC day: nobody is asked again
    assert len(setup.model.prompts) == 2

    setup.clock.advance(timedelta(hours=12))  # the next UTC day
    setup.engine.pick_searches()
    assert len(setup.model.prompts) == 4


def test_a_brief_that_has_ended_gets_no_picks():
    setup = Setup()
    brief_id = setup.running(solo_brief())
    setup.engine.stop(brief_id)

    setup.engine.pick_searches()

    assert setup.model.prompts == []
    assert setup.engine.todays_searches(brief_id) is None


def picked(brief, *picks: dict):
    """Today's checked picks for one running Brief, after the model replied
    with these made-up picks."""
    setup = Setup([reply(*picks)])
    brief_id = setup.running(brief)
    setup.engine.pick_searches()
    return setup.engine.todays_searches(brief_id)


def test_picks_outside_the_reach_are_rejected():
    picks = picked(
        europe_brief(),
        pick("CDG", "SFO", "2027-07-17", "2027-07-17"),
        pick("LHR", "LAX", "2027-07-17", "2027-07-17"),  # LHR isn't in the Reach
        pick("NCE", "ORD", "2027-07-17", "2027-07-17"),  # nor is ORD
    )

    assert [(s.origin, s.destination) for s in picks.searches] == [("CDG", "SFO")]
    assert picks.rejected == (
        "LHR to LAX: LHR is outside the Reach at the start "
        "(NCE, CDG, FCO, MXP)",
        "NCE to ORD: ORD is outside the Reach at the destination "
        "(LAX, EWR, JFK, SFO)",
    )


def test_picks_outside_the_briefs_dates_are_rejected():
    # The Europe Brief leaves no earlier than July 17 and arrives by July 19,
    # with no Stretch on "arrive by".
    picks = picked(
        europe_brief(),
        pick("NCE", "LAX", "2027-07-17", "2027-07-19"),
        pick("NCE", "LAX", "2027-07-16", "2027-07-17"),
        pick("NCE", "LAX", "2027-07-18", "2027-07-20"),
        pick("NCE", "LAX", "2027-07-19", "2027-07-18"),
    )

    assert len(picks.searches) == 1
    assert picks.rejected == (
        'NCE to LAX: 2027-07-16 is before "leave no earlier than" (2027-07-17)',
        'NCE to LAX: 2027-07-20 is after "arrive by" (2027-07-19)',
        "NCE to LAX: the last date (2027-07-18) is before the first (2027-07-19)",
    )


def test_a_stretch_on_arrive_by_lets_picks_run_into_it():
    brief = replace(solo_brief(), arrive_by_stretch_days=1)  # arrive by March 4

    picks = picked(
        brief,
        pick("BOS", "HND", "2027-03-04", "2027-03-05"),
        pick("BOS", "HND", "2027-03-05", "2027-03-06"),
    )

    assert [s.last_date for s in picks.searches] == [date(2027, 3, 5)]
    assert picks.rejected == (
        'BOS to HND: 2027-03-06 is after "arrive by" plus its Stretch (2027-03-05)',
    )


def test_picks_through_a_program_no_booking_group_can_reach_are_rejected():
    # The solo Brief's only card is Chase, which reaches aeroplan alone.
    picks = picked(
        solo_brief(),
        pick("BOS", "HND", "2027-03-02", "2027-03-04", ["aeroplan"]),
        pick("BOS", "HND", "2027-03-02", "2027-03-04", ["aeroplan", "flyingblue"]),
        pick("BOS", "HND", "2027-03-02", "2027-03-04"),  # any program
    )

    assert [s.programs for s in picks.searches] == [
        frozenset({"aeroplan"}),
        frozenset(),
    ]
    assert picks.rejected == (
        "BOS to HND: no Booking Group's cards transfer to flyingblue",
    )


def test_picks_past_the_briefs_share_of_todays_calls_are_rejected():
    # The solo Brief runs alone, so its share is all 600 calls; 597 are
    # already spent today when the model is asked, leaving 3.
    setup = Setup(
        [
            reply(
                pick("BOS", "HND", "2027-03-02", "2027-03-02"),
                pick("BOS", "HND", "2027-03-03", "2027-03-03"),
                pick("BOS", "HND", "2027-03-04", "2027-03-04"),
                pick("BOS", "HND", "2027-03-02", "2027-03-03"),
                pick("BOS", "HND", "2027-03-03", "2027-03-04"),
            )
        ]
    )
    solo_id = setup.running(solo_brief())
    for _ in range(597):
        setup.engine.run_due_searches()

    setup.engine.pick_searches()

    picks = setup.engine.todays_searches(solo_id)
    assert [s.first_date.day for s in picks.searches] == [2, 3, 4]
    assert picks.rejected == (
        "BOS to HND: over the Brief's share of today's calls (3 left)",
        "BOS to HND: over the Brief's share of today's calls (3 left)",
    )


def test_a_search_picked_twice_is_kept_once():
    picks = picked(
        solo_brief(),
        pick("BOS", "HND", "2027-03-02", "2027-03-04"),
        pick("BOS", "HND", "2027-03-02", "2027-03-04"),
    )

    assert len(picks.searches) == 1
    assert picks.rejected == ("BOS to HND: picked twice",)


SOLO_ROUTE = AwardSearch(
    "BOS", "HND", date(2027, 3, 2), date(2027, 3, 4), frozenset({Cabin.BUSINESS})
)


def test_an_unreadable_reply_picks_nothing_and_the_runner_searches_the_route():
    setup = Setup(["Sure! Here are some searches: BOS to HND."])
    solo_id = setup.running(solo_brief())

    setup.engine.pick_searches()
    setup.engine.run_due_searches()

    picks = setup.engine.todays_searches(solo_id)
    assert picks.searches == ()
    assert picks.rejected == ("The model's reply wasn't the JSON asked for.",)
    assert setup.award_source.searches == [SOLO_ROUTE]


def test_when_every_pick_is_refused_the_runner_searches_the_route():
    setup = Setup([reply(pick("BOS", "NRT", "2027-03-02", "2027-03-04"))])
    setup.running(solo_brief())

    setup.engine.pick_searches()
    setup.engine.run_due_searches()

    assert setup.award_source.searches == [SOLO_ROUTE]


def test_when_the_model_fails_the_brief_is_asked_about_again_later_that_day(caplog):
    setup = Setup([reply(pick("BOS", "HND", "2027-03-03", "2027-03-03"))])
    setup.model.failing = True
    solo_id = setup.running(solo_brief())

    setup.engine.pick_searches()
    assert setup.engine.todays_searches(solo_id) is None
    assert "made-up outage" in caplog.text
    setup.engine.run_due_searches()
    assert setup.award_source.searches == [SOLO_ROUTE]

    setup.model.failing = False
    setup.engine.pick_searches()
    assert len(setup.engine.todays_searches(solo_id).searches) == 1


def test_a_pick_code_cant_read_is_refused_and_the_rest_are_kept():
    picks = picked(
        solo_brief(),
        {"origin": "BOS", "destination": "HND", "first_date": "March 2"},
        pick("bos", "hnd", "2027-03-02", "2027-03-04", ["Aeroplan"]),
    )

    assert picks.searches == (
        replace(SOLO_ROUTE, programs=frozenset({"aeroplan"})),
    )
    assert picks.rejected == ("Pick 1 isn't a search code can read",)


def test_the_model_is_told_only_the_last_14_days_of_the_search_record():
    setup = Setup([reply(pick("NCE", "LAX", "2027-07-17", "2027-07-17"))])
    setup.running(europe_brief())
    setup.engine.run_due_searches()
    setup.clock.advance(timedelta(days=15))

    setup.engine.pick_searches()

    [prompt] = setup.model.prompts
    assert "Searches made so far, most recent first:\n(none yet)" in prompt


def test_the_model_is_told_the_reach_dates_programs_calls_and_search_record():
    setup = Setup([reply(pick("NCE", "LAX", "2027-07-17", "2027-07-17"))])
    setup.award_source.failing_routes.add(("NCE", "LAX"))
    setup.running(europe_brief())
    setup.engine.run_due_searches()  # yesterday's route search: the call failed
    setup.clock.advance(timedelta(days=1))

    setup.engine.pick_searches()

    [prompt] = setup.model.prompts
    for expected in [
        "NCE, CDG, FCO, MXP",  # where the award flight may begin
        "LAX, EWR, JFK, SFO",  # where it may end
        "2027-07-17",
        "2027-07-19",
        "aeroplan, flyingblue, virginatlantic",
        "600 calls",
        "NCE to LAX, 2027-07-17 to 2027-07-19, any program: failed",
    ]:
        assert expected in prompt
