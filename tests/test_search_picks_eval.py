"""Eval of the daily search picks on the Europe Brief, over several days of
recorded model replies (made up; see tests/fixtures/search_picks/README.md).

Each day the Engine asks the model, checks its picks (each a few airports at
each end over some date ranges, expanded by code into searches of one call
each), and the runner runs
them every 2 minutes from 06:00 to midnight UTC. The eval checks every day's
accepted picks cover the monitor's two searches (NCE to LAX and LHR to LAX in
premium economy on July 17) plus other airports and dates within the Reach,
and that the day stays within the Brief's share of calls, repeating each
pick only once the repeat interval (6 hours) has passed. It then compares the days: together they
should reach further than any one day.

To judge a new model or prompt, record its replies into the fixtures folder
the same way and rerun this file.
"""

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from travel_scout.brief import Cabin, CardProgram, Reach
from travel_scout.engine import DAILY_CALLS, REPEAT_INTERVAL, Engine
from travel_scout.fakes import (
    FakeAwardSource,
    FakeClock,
    FakeMailer,
    FakeModel,
    FakePositioningPrices,
    FakeSpendMeter,
    InMemoryStorage,
)
from travel_scout.ports import AwardSearch, SearchPicks
from travel_scout.transfer_partners import TransferPartner, TransferPartnerList

from briefs import europe_brief

RECORDINGS = sorted((Path(__file__).parent / "fixtures" / "search_picks").glob("europe_day_*.txt"))
FIRST_DAY = datetime(2027, 6, 1, 6, tzinfo=timezone.utc)

# The monitor's two fixed searches, from seats-aero-monitor's SEARCH_QUERIES.
MONITOR_SEARCHES = [("NCE", "LAX"), ("LHR", "LAX")]
MONITOR_DATE = date(2027, 7, 17)
MONITOR_CABIN = Cabin.PREMIUM_ECONOMY


def eval_brief():
    """The Europe Brief, with the Reach at the start covering the hubs the
    monitor's search already uses (LHR, and the 1-stop hubs it names)."""
    return replace(
        europe_brief(),
        origin_reach=Reach(
            "European hubs reachable from Nice",
            airports=frozenset({"LHR", "CDG", "AMS", "MAD", "FCO", "MXP"}),
        ),
    )


def made_up_partners(today: date) -> TransferPartnerList:
    chase, amex, cap1 = CardProgram.CHASE, CardProgram.AMEX, CardProgram.CAPITAL_ONE
    return TransferPartnerList(
        partners=(
            TransferPartner(chase, "aeroplan"),
            TransferPartner(chase, "united"),
            TransferPartner(chase, "flyingblue"),
            TransferPartner(chase, "virginatlantic"),
            TransferPartner(amex, "aeroplan"),
            TransferPartner(amex, "delta"),
            TransferPartner(amex, "flyingblue"),
            TransferPartner(cap1, "flyingblue"),
            TransferPartner(cap1, "virginatlantic"),
        ),
        last_checked=today,
    )


def run_days() -> list[tuple[SearchPicks, list[AwardSearch]]]:
    """Each recorded day: the accepted picks and the calls the runner made."""
    replies = [path.read_text() for path in RECORDINGS]
    clock = FakeClock(FIRST_DAY)
    award_source = FakeAwardSource()
    engine = Engine(
        award_source=award_source,
        positioning_prices=FakePositioningPrices(),
        model=FakeModel(replies),
        mailer=FakeMailer(),
        clock=clock,
        storage=InMemoryStorage(),
        spend_meter=FakeSpendMeter(),
        planner_email="planner@example.com",
        app_url="https://travel-scout.example",
    )
    engine.keep_transfer_partners(made_up_partners(FIRST_DAY.date()))
    brief_id = engine.draft(eval_brief())
    engine.approve(brief_id, version=1)

    days = []
    for _ in replies:
        engine.pick_searches()
        picks = engine.todays_searches(brief_id)
        before = len(award_source.searches)
        for _ in range(RUNS_A_DAY):
            engine.run_due_searches()
            clock.advance(RUN_EVERY)
        days.append((picks, award_source.searches[before:]))
        clock.advance(timedelta(hours=6))  # 06:00 the next day
    return days


RUN_EVERY = timedelta(minutes=2)
RUNS_A_DAY = timedelta(hours=18) // RUN_EVERY  # 06:00 to midnight


DAYS = run_days()


def covers(search: AwardSearch, origin: str, destination: str) -> bool:
    return (
        search.covers(origin, destination)
        and search.first_date <= MONITOR_DATE <= search.last_date
        and MONITOR_CABIN in search.cabins
    )


def test_there_are_several_recorded_days():
    assert len(DAYS) >= 3


@pytest.mark.parametrize("day", range(len(DAYS)))
def test_each_day_covers_the_monitors_two_searches(day):
    picks, _ = DAYS[day]

    for origin, destination in MONITOR_SEARCHES:
        assert any(covers(s, origin, destination) for s in picks.searches), (
            f"day {day + 1} misses the monitor's {origin} to {destination}"
        )


@pytest.mark.parametrize("day", range(len(DAYS)))
def test_each_day_tries_other_airports_and_dates_within_the_reach(day):
    picks, _ = DAYS[day]
    brief = eval_brief()

    origins = {a for s in picks.searches for a in s.origins}
    destinations = {a for s in picks.searches for a in s.destinations}
    dates = {
        s.first_date + timedelta(days=n)
        for s in picks.searches
        for n in range((s.last_date - s.first_date).days + 1)
    }
    assert origins - {"NCE", "LHR"}, "no other origin airport"
    assert destinations - {"LAX"}, "no other destination airport"
    assert dates - {MONITOR_DATE}, "no other date"
    for s in picks.searches:  # code only lets through what the Brief allows
        assert s.origins <= brief.origin_airports
        assert s.destinations <= brief.destination_airports
        assert brief.leave_no_earlier_than <= s.first_date <= s.last_date <= brief.arrive_by


@pytest.mark.parametrize("day", range(len(DAYS)))
def test_each_day_stays_within_the_briefs_share_of_calls(day):
    picks, calls = DAYS[day]

    # Until the repeat interval was added, the runner repeated these few
    # picks until the whole share of 600 was spent. Now an identical search
    # waits 6 hours, so from 06:00 each pick runs at 06:00, 12:00 and 18:00
    # and the rest of the share goes unused.
    assert len(picks.searches) <= DAILY_CALLS
    assert len(calls) <= DAILY_CALLS
    assert set(calls) == set(picks.searches)  # only the accepted picks ran
    windows = timedelta(hours=18) // REPEAT_INTERVAL
    assert all(calls.count(search) == windows for search in picks.searches)


def test_the_days_together_reach_every_airport_in_the_reach():
    brief = eval_brief()
    searches = [s for picks, _ in DAYS for s in picks.searches]

    assert {a for s in searches for a in s.origins} == brief.origin_airports
    assert {a for s in searches for a in s.destinations} == brief.destination_airports


def test_picks_outside_the_reach_were_refused_not_run():
    rejected = [reason for picks, _ in DAYS for reason in picks.rejected]

    assert rejected == [
        "LHR to ORD/LAX: ORD is outside the Reach at the destination "
        "(LAX, EWR, JFK, SFO)"
    ]
