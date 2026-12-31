"""Which cash search goes out next: one queue for every running Cash Brief,
spread over the UTC day.

Each UTC day every running Cash Brief's searches are due: each departure
date not yet passed x each Acceptable Cabin x origin/destination pair
(every other date that day if the Brief searches every other day). The
Briefs' searches are taken in turn into one queue, and the day is cut into
as many equal slots: the queue's first search may go from midnight, the
second one slot later, and so on. A run of the job makes at most one search,
so searches never go out in a burst.

A failed search is tried again after each of `RETRY_WAITS` in turn, so up to
3 more times over about three and a half hours, then given up for the day.
Of the searches whose time has come, the one waiting longest goes first.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from itertools import zip_longest

from travel_scout.brief import CashBrief
from travel_scout.cash_allowance import last_departure
from travel_scout.ports import CashSearch, CashSearchRecord

DAY = timedelta(days=1)

LEAST_GAP = timedelta(minutes=10)
"""The least time between two cash searches, for any Briefs. When the queue
is cut again (a Brief approved mid-day), searches whose new slots have
passed go one by one this far apart instead of in back-to-back runs."""

RETRY_WAITS = (timedelta(minutes=30), timedelta(hours=1), timedelta(hours=2))
"""How long after each failed try of a search the next one may go."""


def searches_today(brief: CashBrief, today: date) -> list[CashSearch]:
    """The Brief's searches due today, by departure date, then cabin, then
    route. Dates before today drop out. Searching every other day, a date is
    searched on the days an even number of days before it, so each date is
    searched every other day."""
    first = max(today, brief.leave_no_earlier_than)
    dates = [first + timedelta(days=n) for n in range((last_departure(brief) - first).days + 1)]
    if brief.every_other_day:
        dates = [day for day in dates if (day - today).days % 2 == 0]
    return [
        CashSearch(origin, destination, day, cabin)
        for day in dates
        for cabin in brief.acceptable_cabins
        for origin in brief.origin.search_ids
        for destination in brief.destination.search_ids
    ]


@dataclass(frozen=True)
class Due:
    """One search in the day's queue and the earliest time it may go."""

    brief_id: str
    search: CashSearch
    from_: datetime


def queue(briefs: list[tuple[str, CashBrief]], today: date) -> list[Due]:
    """Every Brief's searches today, taken one from each Brief in turn, each
    given the next slot of the day."""
    per_brief = [[(brief_id, s) for s in searches_today(brief, today)] for brief_id, brief in briefs]
    taken = [item for turn in zip_longest(*per_brief) for item in turn if item is not None]
    if not taken:
        return []
    midnight = datetime(today.year, today.month, today.day, tzinfo=timezone.utc)
    slot = DAY / len(taken)
    return [Due(brief_id, search, midnight + slot * n) for n, (brief_id, search) in enumerate(taken)]


def untried(due: list[Due], records_today: list[CashSearchRecord]) -> list[Due]:
    """The queue's searches not tried yet today."""
    tried = {(r.brief_id, r.search) for r in records_today}
    return [item for item in due if (item.brief_id, item.search) not in tried]


def next_search(
    due: list[Due], records_today: list[CashSearchRecord], now: datetime
) -> Due | None:
    """The search to make now, or None. A search not tried today may go from
    its slot; one whose tries today all failed may go `RETRY_WAITS` after its
    last try, until it has had them all. Of those whose time has come, the
    earliest goes, and in queue order among equals. None goes within
    `LEAST_GAP` of the last try."""
    if records_today and now - max(r.at for r in records_today) < LEAST_GAP:
        return None
    tries: dict[tuple, list[CashSearchRecord]] = {}
    for record in records_today:
        tries.setdefault((record.brief_id, record.search), []).append(record)
    ready = []
    for item in due:
        tried = tries.get((item.brief_id, item.search), [])
        if not tried:
            ready.append((item.from_, item))
        elif all(r.failure for r in tried) and len(tried) <= len(RETRY_WAITS):
            ready.append((tried[-1].at + RETRY_WAITS[len(tried) - 1], item))
    ready = [(at, item) for at, item in ready if at <= now]
    if not ready:
        return None
    return min(ready, key=lambda pair: pair[0])[1]
