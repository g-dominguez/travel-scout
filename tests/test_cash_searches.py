"""Daily cash searches at the Engine seam: each running Cash Brief's due
searches go through one queue spread over the UTC day, one search a run at
most, within the daily allowance, with retries after a failure. The job runs
every 2 minutes, as hosted. Fares and places are made up."""

from dataclasses import replace

import pytest
from datetime import date, datetime, timedelta, timezone

from briefs import cash_brief
from travel_scout import handlers
from travel_scout.brief import BriefHistory, EndReason
from travel_scout.chat import MessageKind, Thread
from travel_scout.engine import Engine
from travel_scout.brief import Cabin
from travel_scout.fakes import (
    FakeAwardSource,
    FakeCashFares,
    FakeClock,
    FakeMailer,
    FakeModel,
    FakePositioningPrices,
    FakeSchedules,
    FakeSpendMeter,
    InMemoryFirecrawlCredits,
    InMemoryStorage,
)
from travel_scout.ports import CashFareError
from travel_scout.spend import CASH, FirecrawlCreditCounter

FIRST_DAY = datetime(2027, 5, 4, tzinfo=timezone.utc)  # the Brief's first departure date
RUN_EVERY = timedelta(minutes=2)


class World:
    """An Engine with fake cash fares whose credits are counted as hosted."""

    def __init__(self, now: datetime = FIRST_DAY, schedules=None) -> None:
        self.clock = FakeClock(now)
        self.storage = InMemoryStorage()
        self.credits = InMemoryFirecrawlCredits()
        self.counter = FirecrawlCreditCounter(self.credits, self.clock)
        self.fares = FakeCashFares(on_credits=self.counter.for_use(CASH))
        self.engine = Engine(
            award_source=FakeAwardSource(),
            positioning_prices=FakePositioningPrices(),
            model=FakeModel(),
            mailer=FakeMailer(),
            clock=self.clock,
            storage=self.storage,
            spend_meter=FakeSpendMeter(),
            planner_email="planner@example.com",
            app_url="https://travel-scout.example",
            cash_fares=self.fares,
            firecrawl_credits=self.credits,
            schedules=schedules,
        )
        self.searched_at: list[datetime] = []

    def running(self, brief) -> str:
        """Approves the Brief in its own chat thread, as the Chat does."""
        brief_id = self.storage.add_thread(Thread(owner_id=brief.owner_id, messages=()))
        self.storage.save_brief(brief_id, BriefHistory(brief))
        self.engine.approve(brief_id, 1)
        return brief_id

    def notes(self, brief_id: str) -> list[str]:
        """What Travel Scout said in the Brief's thread."""
        return [
            m.text
            for m in self.storage.thread(brief_id).messages
            if m.kind == MessageKind.NOTE
        ]

    def run_until(self, end: datetime) -> None:
        """Runs the job every 2 minutes until `end`, noting when each search went out."""
        while self.clock.now() < end:
            before = len(self.fares.searches)
            self.engine.run_due_searches()
            self.searched_at += [self.clock.now()] * (len(self.fares.searches) - before)
            self.clock.advance(RUN_EVERY)


def searched(fares: FakeCashFares) -> list[tuple]:
    """(origin, destination, departure date, cabin) of each search, in order."""
    return [(o, d, on, cabin) for o, d, on, cabin, _party, _filters in fares.searches]


LONDON = "/m/04jpl"


def test_a_three_date_two_cabin_brief_makes_six_searches_spread_over_the_day():
    world = World()
    world.running(cash_brief())

    world.run_until(FIRST_DAY + timedelta(days=1))

    assert sorted(searched(world.fares)) == sorted(
        ("DEN", LONDON, date(2027, 5, day), cabin)
        for day in (4, 5, 6)
        for cabin in ("economy", "premium_economy")
    )
    gaps = [b - a for a, b in zip(world.searched_at, world.searched_at[1:])]
    assert min(gaps) >= timedelta(hours=4) - RUN_EVERY


def test_when_the_allowance_runs_out_the_rest_wait_and_the_thread_says_how_many():
    world = World()
    brief_id = world.running(cash_brief())
    # Earlier cash use today (such as city lookups) leaves room for 4 searches.
    world.credits.add(FIRST_DAY.date(), CASH, 130)

    world.run_until(FIRST_DAY + timedelta(days=1))

    assert len(world.fares.searches) == 4
    assert world.notes(brief_id) == [
        "Today's cash allowance of 150 credits is used up, so 2 of this "
        "Brief's searches wait until tomorrow (UTC)."
    ]


def one_search_a_day(days: int = 1):
    """The example Cash Brief cut to economy, departing on the first `days` days."""
    brief = cash_brief()
    return replace(
        brief,
        acceptable_cabins=(Cabin.ECONOMY,),
        arrive_by=brief.leave_no_earlier_than + timedelta(days=days - 1),
    )


def test_a_rate_limited_search_is_tried_again_half_an_hour_later_and_kept():
    world = World()
    brief_id = world.running(one_search_a_day())
    world.fares.fail_next.append(CashFareError.RATE_LIMITED)

    world.run_until(FIRST_DAY + timedelta(days=1))

    assert world.searched_at == [FIRST_DAY, FIRST_DAY + timedelta(minutes=30)]
    [kept] = world.engine.cash_results(brief_id)
    assert (kept.search.on, kept.search.cabin) == (date(2027, 5, 4), Cabin.ECONOMY)
    assert kept.seen_at == FIRST_DAY + timedelta(minutes=30)


def test_a_blocked_search_is_tried_three_more_times_at_growing_waits_then_given_up():
    world = World()
    brief_id = world.running(one_search_a_day())
    world.fares.failing = CashFareError.BLOCKED

    world.run_until(FIRST_DAY + timedelta(days=1))

    assert world.searched_at == [
        FIRST_DAY,
        FIRST_DAY + timedelta(minutes=30),
        FIRST_DAY + timedelta(hours=1, minutes=30),
        FIRST_DAY + timedelta(hours=3, minutes=30),
    ]
    assert world.engine.cash_results(brief_id) == []


def test_after_a_day_with_no_good_result_the_thread_says_so_the_next_day():
    world = World()
    brief_id = world.running(one_search_a_day(days=2))
    world.fares.failing = CashFareError.BLOCKED

    world.run_until(FIRST_DAY + timedelta(days=1))
    assert world.notes(brief_id) == []
    world.run_until(FIRST_DAY + timedelta(days=1, minutes=10))

    assert world.notes(brief_id) == [
        "No cash search for this Brief got an answer on 2027-05-04: all 8 "
        "tries failed (Google blocked or limited them, or they timed out). "
        "The last good results stay as they were."
    ]


def test_out_of_credits_stops_cash_searching_for_the_day_and_says_so():
    world = World()
    brief_id = world.running(cash_brief())
    world.fares.fail_next.append(CashFareError.OUT_OF_CREDITS)

    world.run_until(FIRST_DAY + timedelta(days=1))

    assert world.searched_at == [FIRST_DAY]
    assert world.notes(brief_id) == [
        "Firecrawl is out of credits, so cash searching has stopped for today "
        "(UTC). It starts again tomorrow."
    ]
    world.run_until(FIRST_DAY + timedelta(days=1, minutes=10))
    assert len(world.searched_at) == 2


def test_a_past_date_isnt_searched_and_the_brief_ends_after_its_last_date():
    schedules = FakeSchedules(on=False)
    world = World(now=FIRST_DAY + timedelta(days=1), schedules=schedules)
    brief_id = world.running(one_search_a_day(days=3))
    assert schedules.on is True

    world.run_until(FIRST_DAY + timedelta(days=3))
    # May 4 had passed when the Brief started; each later date is searched
    # every day until it passes.
    assert [on for _o, _d, on, _cabin in searched(world.fares)] == [
        date(2027, 5, 5),
        date(2027, 5, 6),
        date(2027, 5, 6),
    ]
    assert world.engine.ended_because(brief_id) is None

    world.clock.advance(timedelta(minutes=5) - RUN_EVERY)  # the 00:05 daily check
    world.engine.pick_searches()

    assert world.engine.ended_because(brief_id) == EndReason.ARRIVE_BY_PASSED
    assert world.engine.running_brief_ids() == []
    assert schedules.on is False


def test_searching_every_other_day_searches_each_date_every_other_day():
    world = World()
    world.running(replace(one_search_a_day(days=3), every_other_day=True))

    world.run_until(FIRST_DAY + timedelta(days=2))

    assert [on for _o, _d, on, _cabin in searched(world.fares)] == [
        date(2027, 5, 4),
        date(2027, 5, 6),
        date(2027, 5, 5),
    ]


def test_two_briefs_share_one_queue_taking_turns_one_search_a_run():
    world = World()
    first = world.running(one_search_a_day(days=2))
    second = world.running(
        replace(one_search_a_day(days=2), origin=replace(cash_brief().origin, airports=("SEA",)))
    )

    world.run_until(FIRST_DAY + timedelta(days=1))

    assert [origin for origin, _d, _on, _cabin in searched(world.fares)] == [
        "DEN", "SEA", "DEN", "SEA",
    ]
    assert world.searched_at == [FIRST_DAY + timedelta(hours=6 * n) for n in range(4)]
    assert {first, second} == set(world.engine.running_brief_ids())


@pytest.fixture
def job(monkeypatch):
    """The run_searches job on a World's Engine instead of the hosted one."""

    def on(world: World):
        monkeypatch.setattr(handlers, "_engine", world.engine)
        monkeypatch.setattr(handlers, "_credits", world.counter)
        return handlers.run_searches({}, None)

    return on


def test_the_job_summary_says_how_many_cash_searches_wait_for_the_allowance(job):
    world = World()
    brief_id = world.running(cash_brief())
    world.credits.add(FIRST_DAY.date(), CASH, 130)
    world.run_until(FIRST_DAY + timedelta(hours=23))

    summary = job(world)

    assert summary["briefs"][brief_id] == {
        "cash_tries_today": 4,
        "cash_failed_today": 0,
        "cash_waiting_for_allowance": 2,
        "cash_credits_today": 150,
        "no_cash_answer_yesterday": False,
    }
    assert summary["credits"] == {"positioning": 0, "cash": 0}


def test_the_job_summary_says_when_a_brief_got_no_cash_answer_all_day(job):
    world = World()
    brief_id = world.running(one_search_a_day(days=2))
    world.fares.failing = CashFareError.BLOCKED
    world.run_until(FIRST_DAY + timedelta(days=1))
    world.fares.failing = None

    summary = job(world)

    assert summary["briefs"][brief_id] == {
        "cash_tries_today": 1,
        "cash_failed_today": 0,
        "cash_waiting_for_allowance": 0,
        "cash_credits_today": 5,
        "no_cash_answer_yesterday": True,
    }
    assert summary["credits"] == {"positioning": 0, "cash": 5}


def test_a_brief_approved_mid_day_doesnt_set_off_a_burst_of_searches():
    world = World()
    world.running(cash_brief())
    world.run_until(FIRST_DAY + timedelta(hours=12, minutes=1))
    world.running(replace(cash_brief(), origin=replace(cash_brief().origin, airports=("SEA",))))

    world.run_until(FIRST_DAY + timedelta(days=1))

    gaps = [b - a for a, b in zip(world.searched_at, world.searched_at[1:])]
    assert min(gaps) >= timedelta(minutes=10)
    assert len(world.searched_at) == 12


def test_a_cash_brief_never_says_its_last_build_was_short():
    world = World()
    brief_id = world.storage.add_thread(
        Thread(owner_id="planner-1", messages=(), card_version=1)
    )
    world.storage.save_brief(brief_id, BriefHistory(cash_brief()))
    world.engine.approve(brief_id, 1)
    world.storage.save_builds_short(brief_id, 1)
    assert world.engine.thread(brief_id).approved_version == 1

    assert not world.engine.thread(brief_id).last_build_short
