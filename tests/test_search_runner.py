"""The search runner at the Engine seam: the daily call budget, the search
record and when a Brief ends. Driven with a fake clock; seats are made up."""

from datetime import date, datetime, timedelta, timezone

from dataclasses import replace

import pytest

from travel_scout.brief import Cabin, CardProgram, EndReason
from travel_scout.engine import CallShare, Engine
from travel_scout.fakes import (
    FakeAwardSource,
    FakeClock,
    FakeMailer,
    FakeModel,
    FakePositioningPrices,
    FakeSpendMeter,
    InMemoryStorage,
)
from travel_scout.ports import AwardSeat, Outcome
from travel_scout.transfer_partners import TransferPartner, TransferPartnerList

from briefs import europe_brief, solo_brief

NOON = datetime(2027, 2, 1, 12, tzinfo=timezone.utc)


def made_up_seat() -> AwardSeat:
    """Fits the solo Brief: Boston to Tokyo in business."""
    return AwardSeat(
        program="aeroplan",
        origin="BOS",
        destination="HND",
        departs_on=date(2027, 3, 3),
        cabin=Cabin.BUSINESS,
        points_per_seat=85_000,
        taxes_per_seat=None,
        seats_left=2,
    )


class Setup:
    def __init__(
        self, now: datetime = NOON, seats=(), repeat_interval=timedelta(0)
    ) -> None:
        """Most tests here are about the call budget, so by default an
        identical search may repeat at once (`repeat_interval` 0). Pass None
        for the Engine's own default."""
        self.clock = FakeClock(now)
        settings = {} if repeat_interval is None else {"repeat_interval": repeat_interval}
        self.award_source = FakeAwardSource(list(seats))
        self.engine = Engine(
            award_source=self.award_source,
            positioning_prices=FakePositioningPrices(),
            model=FakeModel(),
            mailer=FakeMailer(),
            clock=self.clock,
            storage=InMemoryStorage(),
            spend_meter=FakeSpendMeter(),
            planner_email="planner@example.com",
            app_url="https://travel-scout.example",
            **settings,
        )
        self.engine.keep_transfer_partners(
            TransferPartnerList(
                partners=(TransferPartner(CardProgram.CHASE, "aeroplan"),),
                last_checked=now.date(),
            )
        )

    def running(self, brief) -> str:
        brief_id = self.engine.draft(brief)
        self.engine.approve(brief_id, version=1)
        return brief_id

    def run(self, times: int) -> None:
        for _ in range(times):
            self.engine.run_due_searches()


def test_the_runner_never_makes_more_than_600_calls_a_day():
    setup = Setup()
    setup.running(solo_brief())

    setup.run(700)

    assert len(setup.award_source.searches) == 600


def test_the_budget_resets_at_midnight_utc():
    setup = Setup(now=datetime(2027, 2, 1, 23, 58, tzinfo=timezone.utc))
    setup.running(solo_brief())
    setup.run(600)

    setup.clock.advance(timedelta(minutes=1))  # 23:59, still the same day
    setup.run(1)
    assert len(setup.award_source.searches) == 600

    setup.clock.advance(timedelta(minutes=1))  # 00:00 UTC, a new day
    setup.run(700)
    assert len(setup.award_source.searches) == 1200


def calls_for(setup: Setup, brief) -> int:
    return sum(
        1
        for search in setup.award_source.searches
        if search.route == f"{brief.origin} to {brief.destination}"
    )


def test_two_running_briefs_split_the_day_evenly():
    setup = Setup()
    solo = setup.running(solo_brief())
    europe = setup.running(europe_brief())

    assert setup.engine.call_share(solo) == CallShare(calls_a_day=300, used_today=0)

    setup.run(400)

    assert calls_for(setup, solo_brief()) == 300
    assert calls_for(setup, europe_brief()) == 300
    assert setup.engine.call_share(solo) == CallShare(calls_a_day=300, used_today=300)
    assert setup.engine.call_share(europe) == CallShare(
        calls_a_day=300, used_today=300
    )


def test_every_search_is_recorded_with_its_outcome():
    setup = Setup(seats=[made_up_seat()])
    solo = setup.running(solo_brief())
    europe = setup.running(europe_brief())

    setup.run(1)
    setup.clock.advance(timedelta(hours=1))
    setup.run(1)

    solo_record = setup.engine.search_record(solo)
    assert [(r.at, r.outcome, r.seats_found) for r in solo_record] == [
        (NOON, Outcome.SEATS, 1),
        (NOON + timedelta(hours=1), Outcome.SEATS, 1),
    ]
    assert solo_record[0].search == setup.award_source.searches[0]
    assert [(r.outcome, r.seats_found) for r in setup.engine.search_record(europe)] == [
        (Outcome.NO_SEATS, 0),
        (Outcome.NO_SEATS, 0),
    ]


def test_a_failed_call_is_recorded_as_failed_not_as_no_seats():
    setup = Setup(seats=[made_up_seat()])
    solo = setup.running(solo_brief())
    setup.run(1)
    setup.engine.build_proposals()

    setup.award_source.failing = True
    setup.clock.advance(timedelta(hours=1))
    setup.run(1)
    setup.engine.build_proposals()

    last = setup.engine.search_record(solo)[-1]
    assert (last.outcome, last.seats_found) == (Outcome.FAILED, 0)
    assert setup.engine.call_share(solo).used_today == 2
    [proposal] = setup.engine.proposals(solo)  # still there: an outage isn't "no seats"
    assert proposal.departs_on == date(2027, 3, 3)


def test_a_search_that_finds_no_seats_clears_the_last_seats_found():
    setup = Setup(seats=[made_up_seat()])
    solo = setup.running(solo_brief())
    setup.run(1)
    setup.engine.build_proposals()

    setup.award_source.seats_gone()
    setup.run(1)
    setup.engine.build_proposals()

    assert setup.engine.search_record(solo)[-1].outcome == Outcome.NO_SEATS
    assert setup.engine.proposals(solo) == []


def test_one_briefs_failed_call_does_not_stop_the_others():
    setup = Setup()
    setup.running(solo_brief())
    europe = setup.running(europe_brief())
    setup.award_source.failing_routes.add(("BOS", "HND"))

    setup.run(1)

    assert [r.outcome for r in setup.engine.search_record(europe)] == [
        Outcome.NO_SEATS
    ]


@pytest.mark.parametrize(
    "end, reason",
    [
        (Engine.booked, EndReason.BOOKED),
        (Engine.pause, None),  # paused, not ended
    ],
)
def test_ending_or_pausing_a_brief_stops_its_searches_and_returns_its_share(end, reason):
    setup = Setup()
    solo = setup.running(solo_brief())
    europe = setup.running(europe_brief())
    setup.run(100)

    end(setup.engine, europe)
    setup.run(1000)

    assert setup.engine.ended_because(europe) == reason
    assert setup.engine.ended_because(solo) is None
    assert calls_for(setup, europe_brief()) == 100
    assert calls_for(setup, solo_brief()) == 500  # the rest of the day's 600
    assert setup.engine.call_share(solo) == CallShare(calls_a_day=600, used_today=500)
    assert setup.engine.call_share(europe) == CallShare(calls_a_day=0, used_today=100)


def test_a_brief_ends_by_itself_once_arrive_by_has_passed():
    # The solo Brief must arrive by March 4, with no Stretch.
    setup = Setup(now=datetime(2027, 3, 4, 23, 59, tzinfo=timezone.utc))
    solo = setup.running(solo_brief())
    setup.run(1)
    assert setup.engine.ended_because(solo) is None

    setup.clock.advance(timedelta(minutes=1))  # March 5, 00:00 UTC
    setup.run(1)

    assert setup.engine.ended_because(solo) == EndReason.ARRIVE_BY_PASSED
    assert len(setup.award_source.searches) == 1
    assert setup.engine.call_share(solo).calls_a_day == 0


def test_a_stretch_on_arrive_by_keeps_the_brief_running_until_it_too_has_passed():
    stretched = replace(solo_brief(), arrive_by_stretch_days=2)  # until March 6
    setup = Setup(now=datetime(2027, 3, 6, 12, tzinfo=timezone.utc))
    brief_id = setup.running(stretched)
    setup.run(1)
    assert setup.engine.ended_because(brief_id) is None

    setup.clock.advance(timedelta(hours=12))  # March 7
    setup.run(1)

    assert setup.engine.ended_because(brief_id) == EndReason.ARRIVE_BY_PASSED
    assert len(setup.award_source.searches) == 1


def test_without_picks_the_route_search_runs_from_today_to_the_last_day_with_its_stretch():
    brief = replace(
        solo_brief(),
        leave_no_earlier_than=date(2027, 1, 20),
        arrive_by=date(2027, 3, 6),
        arrive_by_stretch_days=2,
    )
    setup = Setup()  # 1 Feb 2027, after "leave no earlier than"
    setup.running(brief)

    setup.run(1)

    [search] = setup.award_source.searches
    assert (search.first_date, search.last_date) == (date(2027, 2, 1), date(2027, 3, 8))


def test_seats_gone_from_todays_route_search_are_not_kept_from_yesterdays():
    brief = replace(solo_brief(), leave_no_earlier_than=date(2027, 1, 20))
    setup = Setup(seats=[made_up_seat()])
    brief_id = setup.running(brief)
    setup.run(1)
    setup.engine.build_proposals()
    assert len(setup.engine.proposals(brief_id)) == 1

    setup.clock.advance(timedelta(days=1))
    setup.award_source.seats_gone()
    setup.run(1)
    setup.engine.build_proposals()

    assert setup.engine.proposals(brief_id) == []


def test_without_picks_the_route_search_waits_the_repeat_interval_too():
    setup = Setup(repeat_interval=None)  # the default, 6 hours
    setup.running(solo_brief())

    for _ in range(180):  # every 2 minutes from noon to 18:00
        setup.run(1)
        setup.clock.advance(timedelta(minutes=2))
    assert len(setup.award_source.searches) == 1

    setup.run(1)  # 18:00
    assert len(setup.award_source.searches) == 2


def test_a_failed_route_search_is_tried_again_on_the_next_run():
    setup = Setup(repeat_interval=None)
    setup.running(solo_brief())
    setup.award_source.failing = True
    setup.run(1)

    setup.award_source.failing = False
    setup.clock.advance(timedelta(minutes=2))
    setup.run(1)
    setup.clock.advance(timedelta(minutes=2))
    setup.run(1)

    assert len(setup.award_source.searches) == 2
