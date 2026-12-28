"""The daily search picks: the model picks a Brief's award searches for the
day, and code checks every pick before anything runs.

The model picks airports within the Reach, dates within the Brief's dates, and
which Transfer Partner programs to search. Code refuses any pick outside the
Reach, outside the Brief's dates, through a program none of the Booking Groups'
cards reach, or past the Brief's share of today's calls. Cabins aren't the
model's call: every search covers each Booking Group's Acceptable Cabins.

(The project's design calls this the daily "Plan" step. GLOSSARY.md keeps
"Plan" for Travel Tabby, so the code says "search picks".)
"""

import json
from datetime import date, timedelta

from travel_scout.brief import Brief
from travel_scout.ports import AwardSearch, SearchPicks, SearchRecord

RECORD_LINES = 60
"""The most distinct past searches shown to the model, most recent first."""


def prompt_for(
    brief: Brief,
    *,
    day: date,
    calls_left: int,
    programs: frozenset[str],
    records: list[SearchRecord],
    repeat_every: timedelta = timedelta(hours=6),
) -> str:
    """What the model is asked: the day's award searches for one Brief.
    `repeat_every` is the Engine's repeat interval: the least time between
    two runs of the same search."""
    last_day = brief.arrive_by + timedelta(days=brief.arrive_by_stretch_days)
    cabins = sorted(
        {c.value for g in brief.booking_groups for c in g.acceptable_cabins}
    )
    reach_start = brief.origin_reach.description if brief.origin_reach else "none"
    reach_end = (
        brief.destination_reach.description if brief.destination_reach else "none"
    )
    lines = [
        "You pick today's award seat searches for a one-way trip. Each search "
        "is one call to seats.aero's cached availability: one origin airport, "
        "one destination airport and a range of departure dates. Searches "
        "never book anything.",
        "",
        f"Today (UTC): {day}",
        f"Travelers: {sum(len(g.travelers) for g in brief.booking_groups)}, "
        f"in cabins: {', '.join(cabins)} (every search covers these)",
        f"Starting point: {brief.origin}. Reach at the start: {reach_start}.",
        f"Origin airports allowed: {_airports(brief.origin, brief.origin_airports)}",
        f"Destination: {brief.destination}. Reach at the destination: {reach_end}.",
        "Destination airports allowed: "
        f"{_airports(brief.destination, brief.destination_airports)}",
        f"Departure dates allowed: {brief.leave_no_earlier_than} to {last_day}",
        "Loyalty Programs the travelers' cards transfer to: "
        f"{', '.join(sorted(programs)) or 'none'}",
        f"Calls left today for this trip: {calls_left} calls. The runner runs "
        f"each search you pick at most once every {_hours(repeat_every)} and "
        "never fills the budget with extra repeats, so calls you don't pick "
        "searches for go unused. Pick up to that many distinct searches.",
    ]
    if brief.preferences:
        lines.append(f"Preferences (order only): {'; '.join(brief.preferences)}")
    lines += ["", "Searches made so far, most recent first:"]
    lines += _record_lines(records) or ["(none yet)"]
    lines += [
        "",
        "Spread the calls: pair every origin airport allowed with every "
        "destination airport allowed, and cover the allowed dates both as "
        "the whole range and as single days or short ranges, up to the calls "
        "left. Start with the starting point to the destination. Favor searches "
        "that found seats or haven't run lately; a failed call says nothing "
        "about availability. Restrict a search to programs only when that "
        "helps; an empty list means every program.",
        "Anything outside the airports, dates or programs above is refused.",
        "",
        "Reply with JSON only, in this form:",
        '{"searches": [{"origin": "AAA", "destination": "BBB", '
        '"first_date": "YYYY-MM-DD", "last_date": "YYYY-MM-DD", '
        '"programs": []}]}',
    ]
    return "\n".join(lines)


def _hours(interval: timedelta) -> str:
    """E.g. "6 hours", "1 hour" or "90 minutes"."""
    minutes = int(interval.total_seconds() // 60)
    if minutes % 60:
        return f"{minutes} minute{'s' if minutes != 1 else ''}"
    hours = minutes // 60
    return f"{hours} hour{'s' if hours != 1 else ''}"


def _record_lines(records: list[SearchRecord]) -> list[str]:
    """One line per distinct search: its latest outcome and how often it ran."""
    latest: dict[AwardSearch, SearchRecord] = {}
    runs: dict[AwardSearch, int] = {}
    for record in records:
        latest[record.search] = record
        runs[record.search] = runs.get(record.search, 0) + 1
    newest_first = sorted(latest.values(), key=lambda r: r.at, reverse=True)
    lines = []
    for record in newest_first[:RECORD_LINES]:
        search = record.search
        programs = ", ".join(sorted(search.programs)) or "any program"
        outcome = record.outcome.value
        if record.seats_found:
            outcome += f" ({record.seats_found} found)"
        lines.append(
            f"- {search.origin} to {search.destination}, {search.first_date} to "
            f"{search.last_date}, {programs}: {outcome}; last run "
            f"{record.at:%Y-%m-%d %H:%M} UTC, {runs[search]} run(s)"
        )
    return lines


def check_picks(
    reply: str,
    brief: Brief,
    *,
    day: date,
    calls_left: int,
    programs: frozenset[str],
) -> SearchPicks:
    """The model's reply turned into checked searches, with a reason for each
    pick refused.

    `calls_left` is what remains of the Brief's share of today's calls, and
    `programs` the Loyalty Programs its Booking Groups' cards transfer to.
    Picks are taken in the model's order, so once the calls run out the
    later picks are refused.
    """
    cabins = frozenset(
        cabin for group in brief.booking_groups for cabin in group.acceptable_cabins
    )
    picks = _picks_in(reply)
    if picks is None:
        return SearchPicks(
            day=day,
            searches=(),
            rejected=(UNREADABLE,),
            brief=brief,
            programs=programs,
        )
    searches: list[AwardSearch] = []
    rejected: list[str] = []
    for number, p in enumerate(picks, start=1):
        try:
            search = AwardSearch(
                origin=_airport(p["origin"]),
                destination=_airport(p["destination"]),
                first_date=date.fromisoformat(p["first_date"]),
                last_date=date.fromisoformat(p["last_date"]),
                cabins=cabins,
                programs=frozenset(_program(x) for x in p.get("programs") or ()),
            )
        except (KeyError, TypeError, ValueError, AttributeError):
            rejected.append(f"Pick {number} isn't a search code can read")
            continue
        reason = _refusal(search, brief, programs)
        if reason is None and search in searches:
            reason = "picked twice"
        if reason is None and len(searches) >= calls_left:
            reason = f"over the Brief's share of today's calls ({calls_left} left)"
        if reason:
            rejected.append(f"{search.origin} to {search.destination}: {reason}")
        else:
            searches.append(search)
    return SearchPicks(
        day=day,
        searches=tuple(searches),
        rejected=tuple(rejected),
        brief=brief,
        programs=programs,
    )


UNREADABLE = "The model's reply wasn't the JSON asked for."


def _picks_in(reply: str) -> list | None:
    """The list of picks in the reply, or None if there isn't one. Text
    around the JSON object, such as a code fence, is ignored."""
    start, end = reply.find("{"), reply.rfind("}")
    if start == -1 or end < start:
        return None
    try:
        parsed = json.loads(reply[start : end + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict) or not isinstance(parsed.get("searches"), list):
        return None
    return parsed["searches"]


def _airport(code) -> str:
    if not isinstance(code, str):
        raise TypeError("an airport code is text")
    return code.strip().upper()


def _program(name) -> str:
    if not isinstance(name, str):
        raise TypeError("a program name is text")
    return name.strip().lower()


def _refusal(
    search: AwardSearch, brief: Brief, programs: frozenset[str]
) -> str | None:
    if search.origin not in brief.origin_airports:
        return (
            f"{search.origin} is outside the Reach at the start "
            f"({_airports(brief.origin, brief.origin_airports)})"
        )
    if search.destination not in brief.destination_airports:
        return (
            f"{search.destination} is outside the Reach at the destination "
            f"({_airports(brief.destination, brief.destination_airports)})"
        )
    if search.last_date < search.first_date:
        return (
            f"the last date ({search.last_date}) is before the first "
            f"({search.first_date})"
        )
    if search.first_date < brief.leave_no_earlier_than:
        return (
            f'{search.first_date} is before "leave no earlier than" '
            f"({brief.leave_no_earlier_than})"
        )
    last_day = brief.arrive_by + timedelta(days=brief.arrive_by_stretch_days)
    if search.last_date > last_day:
        limit = '"arrive by"'
        if brief.arrive_by_stretch_days:
            limit += " plus its Stretch"
        return f"{search.last_date} is after {limit} ({last_day})"
    unreachable = sorted(search.programs - programs)
    if unreachable:
        return f"no Booking Group's cards transfer to {', '.join(unreachable)}"
    return None


def _airports(home: str, airports: frozenset[str]) -> str:
    """E.g. "NCE, CDG, FCO, MXP": the Brief's own airport, then the Reach."""
    return ", ".join([home, *sorted(airports - {home})])
