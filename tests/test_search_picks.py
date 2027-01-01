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
from travel_scout.ports import AwardSearch, AwardSeat, SearchPicks
from travel_scout.search_picks import MAX_DATE_RANGES, MAX_PICKS, MAX_ROUTES
from travel_scout.transfer_partners import TransferPartner, TransferPartnerList

from briefs import europe_brief, solo_brief

NOON = datetime(2027, 2, 1, 12, tzinfo=timezone.utc)
PE_AND_Y = frozenset({Cabin.PREMIUM_ECONOMY, Cabin.ECONOMY})


def group(origins, destinations, *dates: tuple[str, str], programs=()) -> dict:
    """One pick in the model's reply: every route from `origins` to
    `destinations`, over each (first, last) range of dates."""
    return {
        "origins": list(origins),
        "destinations": list(destinations),
        "dates": [list(d) for d in dates],
        "programs": list(programs),
    }


def made_up_seat(origin: str, destination: str, on: date) -> AwardSeat:
    return AwardSeat(
        program="aeroplan",
        origin=origin,
        destination=destination,
        departs_on=on,
        cabin=Cabin.PREMIUM_ECONOMY,
        points_per_seat=55_000,
        taxes_per_seat=None,
        seats_left=6,
    )


def pick(origin, destination, first, last, programs=()) -> dict:
    """A pick of one route over one range of dates."""
    return group([origin], [destination], (first, last), programs=programs)


def reply(*picks: dict) -> str:
    return json.dumps({"picks": list(picks)})


class Setup:
    def __init__(self, replies=(), now: datetime = NOON, **settings) -> None:
        self.clock = FakeClock(now)
        self.model = FakeModel(list(replies))
        self.award_source = FakeAwardSource()
        self.storage = InMemoryStorage()
        self.engine = Engine(
            award_source=self.award_source,
            positioning_prices=FakePositioningPrices(),
            model=self.model,
            mailer=FakeMailer(),
            clock=self.clock,
            storage=self.storage,
            spend_meter=FakeSpendMeter(),
            planner_email="planner@example.com",
            app_url="https://travel-scout.example",
            **settings,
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

    def approve_new_version(self, brief_id: str, changed) -> int:
        """The Planner approves a changed Brief as its next version."""
        history = self.storage.brief(brief_id)
        version = history.revise(changed)
        self.storage.save_brief(brief_id, history)
        self.engine.approve(brief_id, version)
        return version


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
    for _ in range(3):  # the third run finds both picks made just now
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
    assert setup.award_source.searches == [nce_lax, cdg_jfk]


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
    setup.engine.booked(brief_id)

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

    assert [s.route for s in picks.searches] == ["CDG to SFO"]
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
        ],
        repeat_interval=timedelta(0),  # so the route search can spend 597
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
        {"origins": ["BOS"], "destinations": ["HND"], "dates": [["March 2"]]},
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


def test_approving_a_new_version_picks_again_that_day_for_the_new_version():
    # Version 1 has no Reach; version 2 adds airports at both ends. Picks
    # belong to the approved version, so version 1's don't carry over.
    no_reach = replace(europe_brief(), origin_reach=None, destination_reach=None)
    setup = Setup(
        [
            reply(pick("NCE", "LAX", "2027-07-17", "2027-07-17")),
            reply(
                pick("CDG", "JFK", "2027-07-17", "2027-07-17"),
                pick("FCO", "SFO", "2027-07-18", "2027-07-18"),
            ),
        ]
    )
    brief_id = setup.running(no_reach)
    setup.engine.pick_searches()
    setup.engine.run_due_searches()

    setup.clock.advance(timedelta(hours=1))  # the same UTC day
    setup.approve_new_version(brief_id, europe_brief())
    setup.engine.pick_searches()

    assert len(setup.model.prompts) == 2
    assert "NCE, CDG, FCO, MXP" in setup.model.prompts[1]  # version 2's Reach
    assert "599 calls" in setup.model.prompts[1]  # what is left today
    picks = setup.engine.todays_searches(brief_id)
    assert [s.route for s in picks.searches] == ["CDG to JFK", "FCO to SFO"]
    setup.engine.run_due_searches()
    assert setup.award_source.searches[-1].origins == {"CDG"}


def test_old_picks_stop_driving_searches_once_a_new_version_is_approved():
    # If the new picks can't be made (here the model fails), the runner
    # searches the new version's own route rather than the old picks.
    setup = Setup([reply(pick("BOS", "HND", "2027-03-03", "2027-03-03"))])
    brief_id = setup.running(solo_brief())
    setup.engine.pick_searches()

    setup.approve_new_version(
        brief_id, replace(solo_brief(), arrive_by=date(2027, 3, 5))
    )
    setup.model.failing = True
    setup.engine.pick_searches()
    setup.engine.run_due_searches()

    assert setup.engine.todays_searches(brief_id) is None
    assert setup.award_source.searches == [
        replace(SOLO_ROUTE, last_date=date(2027, 3, 5))
    ]


def run_every_two_minutes(setup: Setup, until: timedelta) -> None:
    """The scheduled runner, every 2 minutes for `until`."""
    for _ in range(until // timedelta(minutes=2)):
        setup.engine.run_due_searches()
        setup.clock.advance(timedelta(minutes=2))


def test_one_pick_is_not_repeated_until_six_hours_have_passed():
    # Seen live: one pick ran every 2 minutes. An identical search waits
    # the repeat interval (6 hours by default); leftover calls go unused.
    setup = Setup([reply(pick("NCE", "LAX", "2027-07-17", "2027-07-17"))])
    brief_id = setup.running(europe_brief())
    setup.engine.pick_searches()

    run_every_two_minutes(setup, timedelta(hours=6))
    assert len(setup.award_source.searches) == 1
    assert setup.engine.call_share(brief_id).used_today == 1

    run_every_two_minutes(setup, timedelta(minutes=2))  # 18:00, 6 hours on
    assert len(setup.award_source.searches) == 2


def test_each_pick_runs_once_before_any_repeats_and_then_the_brief_waits():
    setup = Setup(
        [
            reply(
                pick("NCE", "LAX", "2027-07-17", "2027-07-17"),
                pick("CDG", "JFK", "2027-07-17", "2027-07-17"),
                pick("FCO", "SFO", "2027-07-18", "2027-07-18"),
            )
        ]
    )
    setup.running(europe_brief())
    setup.engine.pick_searches()

    run_every_two_minutes(setup, timedelta(hours=1))

    assert [s.route for s in setup.award_source.searches] == [
        "NCE to LAX",
        "CDG to JFK",
        "FCO to SFO",
    ]


def test_a_failed_pick_is_tried_again_on_the_next_run():
    # A failed call says nothing about availability, so it doesn't wait
    # the repeat interval the way "no seats" does.
    setup = Setup([reply(pick("NCE", "LAX", "2027-07-17", "2027-07-17"))])
    setup.award_source.failing_routes.add(("NCE", "LAX"))
    setup.running(europe_brief())
    setup.engine.pick_searches()

    run_every_two_minutes(setup, timedelta(minutes=2))
    setup.award_source.failing_routes.clear()
    run_every_two_minutes(setup, timedelta(minutes=10))

    nce_lax = AwardSearch("NCE", "LAX", date(2027, 7, 17), date(2027, 7, 17), PE_AND_Y)
    assert setup.award_source.searches == [nce_lax, nce_lax]


def test_the_repeat_interval_is_a_setting():
    setup = Setup([reply(pick("NCE", "LAX", "2027-07-17", "2027-07-17"))])
    setup.engine = Engine(
        award_source=setup.award_source,
        positioning_prices=FakePositioningPrices(),
        model=setup.model,
        mailer=FakeMailer(),
        clock=setup.clock,
        storage=setup.storage,
        spend_meter=FakeSpendMeter(),
        planner_email="planner@example.com",
        app_url="https://travel-scout.example",
        repeat_interval=timedelta(hours=1),
    )
    setup.running(europe_brief())
    setup.engine.pick_searches()

    run_every_two_minutes(setup, timedelta(hours=1, minutes=2))

    assert len(setup.award_source.searches) == 2


def test_the_model_is_told_to_spread_the_calls_across_the_reach_and_dates():
    # Seen live: one pick for a 600-call share, after the prompt said fewer
    # searches are refreshed more often. Repeats now wait 6 hours, so calls
    # not picked go unused.
    setup = Setup([reply(pick("NCE", "LAX", "2027-07-17", "2027-07-17"))])
    setup.running(europe_brief())

    setup.engine.pick_searches()

    [prompt] = setup.model.prompts
    assert "fewer" not in prompt
    assert "at most once every 6 hours" in prompt
    assert "calls you don't pick searches for go unused" in prompt
    assert "cover every origin airport allowed and every destination airport allowed" in prompt


# --- Several airports in one call, and a reply that stays short ---------------


def test_one_pick_covers_several_airports_with_one_call_per_date_range():
    seat_on_a_hub_route = made_up_seat("CDG", "JFK", date(2027, 7, 18))
    setup = Setup(
        [
            reply(
                group(
                    ["NCE", "CDG"],
                    ["LAX", "JFK"],
                    ("2027-07-17", "2027-07-19"),
                    ("2027-07-18", "2027-07-18"),
                )
            )
        ]
    )
    setup.award_source.seats_back([seat_on_a_hub_route])
    brief_id = setup.running(europe_brief())

    setup.engine.pick_searches()
    for _ in range(3):
        setup.engine.run_due_searches()

    hubs = dict(origins={"NCE", "CDG"}, destinations={"LAX", "JFK"}, cabins=PE_AND_Y)
    assert setup.award_source.searches == [
        AwardSearch(first_date=date(2027, 7, 17), last_date=date(2027, 7, 19), **hubs),
        AwardSearch(first_date=date(2027, 7, 18), last_date=date(2027, 7, 18), **hubs),
    ]
    assert setup.engine.call_share(brief_id).used_today == 2
    records = setup.engine.search_record(brief_id)
    assert [r.seats_found for r in records] == [1, 1]


def test_a_pick_with_an_airport_outside_the_reach_is_refused_whole():
    picks = picked(
        europe_brief(),
        group(["NCE", "LHR"], ["LAX", "SFO"], ("2027-07-17", "2027-07-17")),
        group(["NCE"], ["LAX", "ORD"], ("2027-07-17", "2027-07-17")),
    )

    assert picks.searches == ()
    assert picks.rejected == (
        "NCE/LHR to LAX/SFO: LHR is outside the Reach at the start "
        "(NCE, CDG, FCO, MXP)",
        "NCE to LAX/ORD: ORD is outside the Reach at the destination "
        "(LAX, EWR, JFK, SFO)",
    )


EUROPEAN_HUBS = {"CDG", "FCO", "MXP", "LHR", "AMS", "FRA", "MAD", "MUC", "ZRH", "BCN"}
US_HUBS = {
    "JFK", "EWR", "SFO", "ORD", "DFW", "SEA", "BOS",
    "IAD", "ATL", "DEN", "IAH", "MIA", "PHX", "LAS",
}


def live_sized_brief():
    """The live Brief's size: 11 start airports (NCE and 10 in the Reach), 15
    end airports (LAX and 14), July 17 to 19 plus a 2-day Stretch."""
    brief = europe_brief()
    return replace(
        brief,
        origin_reach=replace(brief.origin_reach, airports=frozenset(EUROPEAN_HUBS)),
        destination_reach=replace(brief.destination_reach, airports=frozenset(US_HUBS)),
        arrive_by_stretch_days=2,
    )


def test_at_the_live_briefs_size_the_prompt_asks_for_a_bounded_reply():
    # Seen live: asked to pair every origin with every destination, the model
    # wrote 16,000 tokens, the cap, and the cut-off JSON was refused whole.
    setup = Setup([reply(pick("NCE", "LAX", "2027-07-17", "2027-07-17"))])
    setup.running(live_sized_brief())

    setup.engine.pick_searches()

    [prompt] = setup.model.prompts
    assert "pair every origin" not in prompt
    assert f"at most {MAX_PICKS} picks" in prompt
    assert f"at most {MAX_DATE_RANGES} date ranges" in prompt
    # The largest reply the prompt allows: every pick names every airport
    # and the most date ranges. At about 4 characters a token, under 16,000
    # characters is under a quarter of the 16,000-token cap.
    every_airport = group(
        ["NCE", *sorted(EUROPEAN_HUBS)],
        ["LAX", *sorted(US_HUBS)],
        *[("2027-07-17", "2027-07-21")] * MAX_DATE_RANGES,
        programs=["aeroplan", "flyingblue", "virginatlantic"],
    )
    largest = json.dumps({"picks": [every_airport] * MAX_PICKS}, indent=1)
    assert len(largest) < 16_000


def test_a_pick_over_more_airport_pairs_than_one_call_holds_is_split():
    every_airport = group(
        ["NCE", *sorted(EUROPEAN_HUBS)],
        ["LAX", *sorted(US_HUBS)],
        ("2027-07-17", "2027-07-21"),
    )

    picks = picked(live_sized_brief(), every_airport)

    assert picks.rejected == ()
    assert len(picks.searches) == 8  # 165 pairs, at most 25 a call
    pairs = [
        (o, d) for s in picks.searches for o in s.origins for d in s.destinations
    ]
    assert len(pairs) == len(set(pairs)) == 11 * 15
    assert all(
        len(s.origins) * len(s.destinations) <= MAX_ROUTES for s in picks.searches
    )


def test_picks_past_the_most_a_reply_may_hold_are_refused():
    one_day = ("2027-07-17", "2027-07-17")
    too_many_ranges = group(["NCE"], ["JFK"], *[one_day] * (MAX_DATE_RANGES + 1))
    picks = picked(
        live_sized_brief(),
        too_many_ranges,
        *[group(["NCE"], [d], one_day) for d in sorted(US_HUBS)[:MAX_PICKS]],
    )

    assert len(picks.searches) == MAX_PICKS - 1
    assert picks.rejected == (
        f"NCE to JFK: more than {MAX_DATE_RANGES} date ranges",
        f"Pick {MAX_PICKS + 1} and later: more than {MAX_PICKS} picks",
    )


def test_picks_stored_before_they_kept_their_version_are_made_again_that_day():
    # Picks already stored live say only their day, so nothing shows which
    # version they were for: the next run picks again within today's calls.
    setup = Setup([reply(pick("CDG", "JFK", "2027-07-17", "2027-07-17"))])
    brief_id = setup.running(europe_brief())
    setup.storage.save_search_picks(
        brief_id,
        SearchPicks(NOON.date(), (AwardSearch("NCE", "LAX", date(2027, 7, 17), date(2027, 7, 17), PE_AND_Y),)),
    )
    assert setup.engine.todays_searches(brief_id) is None

    setup.engine.pick_searches()

    assert len(setup.model.prompts) == 1
    [search] = setup.engine.todays_searches(brief_id).searches
    assert search.route == "CDG to JFK"


def test_a_changed_transfer_partner_list_picks_again_that_day():
    setup = Setup(
        [
            reply(pick("NCE", "LAX", "2027-07-17", "2027-07-17")),
            reply(pick("NCE", "LAX", "2027-07-17", "2027-07-17", ["united"])),
        ]
    )
    brief_id = setup.running(europe_brief())
    setup.engine.pick_searches()

    setup.engine.keep_transfer_partners(
        TransferPartnerList(
            partners=(TransferPartner(CardProgram.CHASE, "united"),),
            last_checked=NOON.date(),
        )
    )
    setup.engine.pick_searches()

    assert len(setup.model.prompts) == 2
    [search] = setup.engine.todays_searches(brief_id).searches
    assert search.programs == frozenset({"united"})
