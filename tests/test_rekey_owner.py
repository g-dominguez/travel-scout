"""Moving threads and Briefs to the Planner's Travel Tabby owner ID (issue
#79), through the admin command line on the in-memory storage. The owner IDs
are made up."""

import io
from dataclasses import replace
from datetime import UTC, datetime

from briefs import cash_brief, europe_brief
from travel_scout.admin import run
from travel_scout.brief import BriefHistory, EndReason
from travel_scout.chat import Message, MessageKind, Thread
from travel_scout.fakes import InMemoryStorage

OLD, NEW, OTHER = "old-sub-made-up", "new-sub-made-up", "someone-else-made-up"


def thread(owner: str) -> Thread:
    said = Message(kind=MessageKind.PLANNER, text="From Nice", at=datetime(2027, 1, 2, tzinfo=UTC))
    return Thread(owner_id=owner, messages=(said,))


def award_history(owner: str) -> BriefHistory:
    history = BriefHistory(replace(europe_brief(), owner_id=owner))
    history.revise(replace(europe_brief(), owner_id=owner, arrive_by_stretch_days=1))
    history.approve(2)
    history.end(EndReason.BOOKED)
    return history


def cash_history(owner: str) -> BriefHistory:
    return BriefHistory(replace(cash_brief(), owner_id=owner))


def rekey(storage, *flags: str) -> str:
    out = io.StringIO()
    assert run(["rekey-owner", OLD, NEW, *flags], storage=storage, out=out) == 0
    return out.getvalue()


def test_threads_briefs_and_cash_briefs_with_the_old_id_move_with_every_version():
    storage = InMemoryStorage()
    thread_id = storage.add_thread(thread(OLD))
    award_id = storage.add_brief(award_history(OLD))
    cash_id = storage.add_brief(cash_history(OLD))

    printed = rekey(storage, "--write")

    assert storage.thread(thread_id).owner_id == NEW
    assert storage.thread(thread_id).messages == thread(OLD).messages
    award = storage.brief(award_id)
    assert [v.owner_id for v in award.versions] == [NEW, NEW]
    assert award.versions[1].arrive_by_stretch_days == 1
    assert award.approved_version == 2
    assert award.ended_because == EndReason.BOOKED
    assert [v.owner_id for v in storage.brief(cash_id).versions] == [NEW]
    assert printed == "Moved 1 thread, 1 Brief and 1 Cash Brief.\n"


def test_records_with_any_other_owner_id_are_untouched():
    storage = InMemoryStorage()
    other_thread = storage.add_thread(thread(OTHER))
    other_brief = storage.add_brief(award_history(OTHER))
    storage.add_thread(thread(OLD))

    printed = rekey(storage, "--write")

    assert storage.thread(other_thread) == thread(OTHER)
    assert [v.owner_id for v in storage.brief(other_brief).versions] == [OTHER, OTHER]
    assert printed == "Moved 1 thread, 0 Briefs and 0 Cash Briefs.\n"


def test_a_second_run_changes_nothing():
    storage = InMemoryStorage()
    thread_id = storage.add_thread(thread(OLD))
    brief_id = storage.add_brief(award_history(OLD))
    rekey(storage, "--write")
    moved_thread, moved_brief = storage.thread(thread_id), storage.brief(brief_id)

    printed = rekey(storage, "--write")

    assert printed == "Moved 0 threads, 0 Briefs and 0 Cash Briefs.\n"
    assert storage.thread(thread_id) == moved_thread
    assert storage.brief(brief_id).versions == moved_brief.versions


def test_a_dry_run_counts_and_writes_nothing():
    storage = InMemoryStorage()
    thread_id = storage.add_thread(thread(OLD))
    award_id = storage.add_brief(award_history(OLD))
    storage.add_brief(cash_history(OLD))
    storage.add_brief(cash_history(OLD))

    printed = rekey(storage)

    assert printed == (
        "Would move 1 thread, 1 Brief and 2 Cash Briefs. "
        "Nothing written; add --write to move them.\n"
    )
    assert OLD not in printed and NEW not in printed
    assert storage.thread(thread_id).owner_id == OLD
    assert [v.owner_id for v in storage.brief(award_id).versions] == [OLD, OLD]


def test_the_same_or_an_empty_owner_id_is_refused():
    storage = InMemoryStorage()
    storage.add_thread(thread(OLD))

    for ids in ([OLD, OLD], [OLD, " "]):
        out = io.StringIO()
        assert run(["rekey-owner", *ids, "--write"], storage=storage, out=out) == 2
    assert storage.thread(storage.thread_ids()[0]).owner_id == OLD


def test_a_paused_brief_stays_paused_when_moved():
    storage = InMemoryStorage()
    history = BriefHistory(replace(europe_brief(), owner_id=OLD))
    history.approve(1)
    history.pause()
    brief_id = storage.add_brief(history)

    rekey(storage, "--write")

    assert storage.brief(brief_id).paused is True
