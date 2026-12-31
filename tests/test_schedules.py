"""The busy jobs (searches, building Proposals, alerts) at the Engine seam:
approving a Brief turns them on, and the daily check at 00:05 UTC turns them
off when no Brief is running (issue #43)."""

from datetime import datetime, timedelta, timezone

from travel_scout.brief import BriefHistory, EndReason
from travel_scout.chat import MessageKind, Thread
from travel_scout.engine import Engine
from travel_scout.fakes import (
    FakeAwardSource,
    FakeClock,
    FakeMailer,
    FakeModel,
    FakePositioningPrices,
    FakeSchedules,
    FakeSpendMeter,
    InMemoryStorage,
)

from briefs import solo_brief

NOW = datetime(2027, 2, 1, 0, 5, tzinfo=timezone.utc)


def make_engine(
    schedules: FakeSchedules,
    storage: InMemoryStorage | None = None,
    clock: FakeClock | None = None,
) -> Engine:
    model = FakeModel()
    model.failing = True  # the day's search picks aren't what these tests check
    return Engine(
        award_source=FakeAwardSource(),
        positioning_prices=FakePositioningPrices(),
        model=model,
        mailer=FakeMailer(),
        clock=clock or FakeClock(NOW),
        storage=storage or InMemoryStorage(),
        spend_meter=FakeSpendMeter(),
        planner_email="planner@example.com",
        app_url="https://travel-scout.example",
        schedules=schedules,
    )


def test_approving_a_brief_turns_the_busy_jobs_on_after_saving_it():
    storage = InMemoryStorage()
    schedules = FakeSchedules(on=False)
    engine = make_engine(schedules, storage)
    brief_id = engine.draft(solo_brief())
    schedules.on_turn_on = lambda: running.append(engine.running_brief_ids())
    running: list[list[str]] = []

    engine.approve(brief_id, version=1)

    assert schedules.on is True
    assert running == [[brief_id]]


def thread_with_a_card(storage: InMemoryStorage) -> str:
    """A thread showing the card for version 1 of a made-up Brief."""
    thread_id = storage.add_thread(Thread(owner_id="planner", messages=(), card_version=1))
    storage.save_brief(thread_id, BriefHistory(solo_brief()))
    return thread_id


def test_when_turning_on_fails_the_approval_counts_and_says_when_searches_start():
    storage = InMemoryStorage()
    schedules = FakeSchedules(on=False)
    schedules.failing = True
    engine = make_engine(schedules, storage)
    thread_id = thread_with_a_card(storage)

    engine.approve_thread(thread_id, version=1)

    assert engine.running_brief_ids() == [thread_id]
    approved = engine.thread(thread_id).messages[-1]
    assert approved.kind == MessageKind.APPROVED
    assert "Searches start after the next daily check at 00:05 UTC" in approved.text


def test_the_daily_check_turns_the_jobs_off_when_no_brief_is_running():
    schedules = FakeSchedules(on=True)
    engine = make_engine(schedules)
    engine.draft(solo_brief())  # drafted, never approved

    engine.pick_searches()

    assert schedules.on is False


def test_the_daily_check_turns_the_jobs_on_when_a_brief_is_running():
    schedules = FakeSchedules(on=False)
    engine = make_engine(schedules)
    brief_id = engine.draft(solo_brief())
    engine.approve(brief_id, version=1)
    schedules.on = False  # say the turn-on at approval was lost

    engine.pick_searches()

    assert schedules.on is True


def test_a_brief_past_arrive_by_is_ended_at_the_daily_check_and_the_jobs_go_off():
    schedules = FakeSchedules()
    clock = FakeClock(NOW)
    engine = make_engine(schedules, clock=clock)
    brief_id = engine.draft(solo_brief())  # arrive by 2027-03-04
    engine.approve(brief_id, version=1)
    clock.advance(timedelta(days=60))  # 00:05 on 2027-04-02

    engine.pick_searches()

    assert engine.ended_because(brief_id) == EndReason.ARRIVE_BY_PASSED
    assert schedules.on is False


def test_an_approval_during_the_daily_turn_off_leaves_the_jobs_on():
    storage = InMemoryStorage()
    schedules = FakeSchedules(on=True)
    engine = make_engine(schedules, storage)
    brief_id = engine.draft(solo_brief())
    # The chat's own Engine approves after the check read no running Brief:
    # its turn-on lands just before the check's turn-off takes effect.
    chat = make_engine(schedules, storage)

    def approve_meanwhile() -> None:
        schedules.on_turn_off = None
        chat.approve(brief_id, version=1)

    schedules.on_turn_off = approve_meanwhile

    engine.pick_searches()

    assert engine.running_brief_ids() == [brief_id]
    assert schedules.on is True
