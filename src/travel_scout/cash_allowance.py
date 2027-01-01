"""The daily allowance of Firecrawl credits Cash Briefs share, and the check
that refuses to approve a Cash Brief whose searches won't fit in it.

Each departure date is searched once a day per Acceptable Cabin and
origin/destination pair (every other day if the Brief says so), at 5
credits a search. A city code is one end; a list of airports is one end per
airport. Past departure dates drop out, so the count is from today.
"""

import math
from dataclasses import replace
from datetime import date, timedelta

from travel_scout.brief import CashBrief

CREDITS_PER_SEARCH = 5
"""What one Google Flights search through Firecrawl costs."""

DAILY_CASH_CREDITS = 400
"""Credits a day for all Cash Briefs together (80 searches). The day resets
at midnight UTC."""


def last_departure(brief: CashBrief) -> date:
    """The last departure date: "arrive by" plus any Stretch on it."""
    return brief.arrive_by + timedelta(days=brief.arrive_by_stretch_days)


def departure_dates(brief: CashBrief, today: date) -> int:
    """How many departure dates are left, from today or "leave no earlier
    than", whichever is later."""
    first = max(today, brief.leave_no_earlier_than)
    return max((last_departure(brief) - first).days + 1, 0)


def searches_a_day(brief: CashBrief, today: date) -> int:
    dates = departure_dates(brief, today)
    if brief.every_other_day:
        dates = math.ceil(dates / 2)
    return dates * len(brief.acceptable_cabins) * _routes(brief)


def credits_a_day(brief: CashBrief, today: date) -> int:
    return searches_a_day(brief, today) * CREDITS_PER_SEARCH


def _routes(brief: CashBrief) -> int:
    return len(brief.origin.search_ids) * len(brief.destination.search_ids)


def allowance_refusal(
    brief: CashBrief, others: list[CashBrief], today: date
) -> list[str]:
    """Why the Brief can't be approved alongside the other running Cash
    Briefs, with what would make it fit. Empty means it fits."""
    if departure_dates(brief, today) == 0:
        return [f"Every departure date has passed (the last was {last_departure(brief)})."]
    used = sum(credits_a_day(other, today) for other in others)
    left = max(DAILY_CASH_CREDITS - used, 0)
    needs = credits_a_day(brief, today)
    if needs <= left:
        return []
    share = f"Cash Briefs share {DAILY_CASH_CREDITS} credits a day"
    if used:
        share += f" and the other running Cash Briefs use {used}, leaving {left}"
    reasons = [f"This Brief needs {needs} credits a day ({_workings(brief, today)}). {share}."]
    reasons.append(_narrower(brief, today, left))
    if len(brief.acceptable_cabins) > 1:
        dropped = brief.acceptable_cabins[-1]
        fewer = replace(brief, acceptable_cabins=brief.acceptable_cabins[:-1])
        reasons.append(
            _suggestion(f"drop {dropped.value}", f"Dropping {dropped.value}", credits_a_day(fewer, today), left)
        )
    if not brief.every_other_day:
        halved = replace(brief, every_other_day=True)
        reasons.append(
            _suggestion(
                "search every other day",
                "Searching every other day",
                credits_a_day(halved, today),
                left,
            )
        )
    return reasons


def _workings(brief: CashBrief, today: date) -> str:
    dates = departure_dates(brief, today)
    every = " searched every other day" if brief.every_other_day else ""
    return (
        f"{_count(searches_a_day(brief, today), 'search', 'searches')}: "
        f"{_count(dates, 'departure date')}{every} "
        f"x {_count(len(brief.acceptable_cabins), 'cabin')} "
        f"x {_count(_routes(brief), 'route')}, {CREDITS_PER_SEARCH} credits each"
    )


def _narrower(brief: CashBrief, today: date, left: int) -> str:
    """The most departure dates that fit in what is left."""
    first = max(today, brief.leave_no_earlier_than)
    for dates in range(departure_dates(brief, today) - 1, 0, -1):
        narrower = replace(
            brief,
            leave_no_earlier_than=first,
            arrive_by=first + timedelta(days=dates - 1),
            arrive_by_stretch_days=0,
        )
        credits = credits_a_day(narrower, today)
        if credits <= left:
            return (
                f"To fit, narrow the window to {_count(dates, 'departure date')}: "
                f"{credits} credits a day."
            )
    one_date = replace(brief, leave_no_earlier_than=first, arrive_by=first, arrive_by_stretch_days=0)
    return (
        "Narrowing the window alone isn't enough: one departure date needs "
        f"{credits_a_day(one_date, today)} credits a day."
    )


def _suggestion(do: str, doing: str, credits: int, left: int) -> str:
    if credits <= left:
        return f"To fit, {do}: {credits} credits a day."
    return f"{doing} alone isn't enough: {credits} credits a day."


def _count(n: int, noun: str, plural: str | None = None) -> str:
    return f"{n} {noun if n == 1 else plural or noun + 's'}"
