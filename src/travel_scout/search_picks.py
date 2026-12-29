"""The daily search picks: the model picks a Brief's award searches for the
day, and code checks every pick before anything runs.

The model replies with a few picks, each a set of origin airports, a set of
destination airports, some date ranges and the Transfer Partner programs to
search. Code expands each pick into searches: one per date range, each one
call covering several airports (seats.aero's cached search takes
comma-separated airports), split so no call covers more than MAX_ROUTES
airport pairs. The reply stays short whatever the Brief's size: at most
MAX_PICKS picks of at most MAX_DATE_RANGES ranges each.

Code refuses any pick with an airport outside the Reach, dates outside the
Brief's dates, a program none of the Booking Groups' cards reach, or a search
past the Brief's share of today's calls. Cabins aren't the model's call: every
search covers each Booking Group's Acceptable Cabins.

(The project's design calls this the daily "Plan" step. GLOSSARY.md keeps
"Plan" for Travel Tabby, so the code says "search picks".)
"""

import json
import math
from datetime import date, timedelta

from travel_scout.brief import Brief
from travel_scout.ports import AwardSearch, SearchPicks, SearchRecord

RECORD_LINES = 60
"""The most distinct past searches shown to the model, most recent first."""

MAX_PICKS = 12
"""The most picks a reply may hold. With MAX_DATE_RANGES, this keeps the reply
a few thousand tokens at most, far under the Bedrock adapter's MAX_TOKENS, even
when every pick names all of a large Reach (seen live: 11 by 15 airports)."""

MAX_DATE_RANGES = 6
"""The most date ranges one pick may hold."""

MAX_ROUTES = 25
"""The most airport pairs one call covers. A pick over more is split into
several calls. seats.aero returns at most 1,000 results a call, one per
route, day and program, so this keeps a few days' results within one call."""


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
        "is one call to seats.aero's cached availability, covering several "
        f"origin and destination airports (up to {MAX_ROUTES} airport pairs) "
        "over a range of departure dates. Searches never book anything.",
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
        "searches for go unused.",
    ]
    if brief.preferences:
        lines.append(f"Preferences (order only): {'; '.join(brief.preferences)}")
    lines += ["", "Searches made so far, most recent first:"]
    lines += _record_lines(records) or ["(none yet)"]
    lines += [
        "",
        "Reply with a few picks, not a list of searches. A pick names some "
        "origin airports, some destination airports and some date ranges; "
        "code turns it into searches: one call for each date range, or more "
        f"when the pick has over {MAX_ROUTES} airport pairs ({MAX_ROUTES} "
        "pairs a call). A search picked twice runs once.",
        "Spread the calls: cover every origin airport allowed and every "
        "destination airport allowed, and the allowed dates both as the "
        "whole range and as single days or short ranges, within the calls "
        "left. Start with the starting point to the destination. Favor "
        "searches that found seats or haven't run lately; a failed call says "
        "nothing about availability. Restrict a pick to programs only when "
        "that helps; an empty list means every program.",
        f"Keep the reply short: at most {MAX_PICKS} picks, each with at most "
        f"{MAX_DATE_RANGES} date ranges. No text outside the JSON.",
        "Anything outside the airports, dates or programs above is refused.",
        "",
        "Reply with JSON only, in this form:",
        '{"picks": [{"origins": ["AAA", "BBB"], "destinations": ["CCC"], '
        '"dates": [["YYYY-MM-DD", "YYYY-MM-DD"]], "programs": []}]}',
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
            f"- {search.route}, {search.first_date} to "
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
    pick or search refused.

    `calls_left` is what remains of the Brief's share of today's calls, and
    `programs` the Loyalty Programs its Booking Groups' cards transfer to.
    Each search is one call. Searches are taken in the model's order, so
    once the calls run out the later ones are refused.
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
    for number, p in enumerate(picks[:MAX_PICKS], start=1):
        try:
            origins = _codes(p["origins"], _airport)
            destinations = _codes(p["destinations"], _airport)
            ranges = [_date_range(r) for r in p["dates"]]
            pick_programs = frozenset(_codes(p.get("programs") or [], _program))
            if not (origins and destinations and ranges):
                raise ValueError("a pick needs airports at both ends and dates")
        except (KeyError, TypeError, ValueError, AttributeError):
            rejected.append(f"Pick {number} isn't a search code can read")
            continue
        label = f"{'/'.join(origins)} to {'/'.join(destinations)}"
        reason = _pick_refusal(origins, destinations, pick_programs, brief, programs)
        if reason is None and len(ranges) > MAX_DATE_RANGES:
            reason = f"more than {MAX_DATE_RANGES} date ranges"
        if reason:
            rejected.append(f"{label}: {reason}")
            continue
        for first, last in ranges:
            reason = _date_refusal(first, last, brief)
            if reason:
                rejected.append(f"{label}: {reason}")
                continue
            for some_origins, some_destinations in _split(origins, destinations):
                search = AwardSearch(
                    origins=some_origins,
                    destinations=some_destinations,
                    first_date=first,
                    last_date=last,
                    cabins=cabins,
                    programs=pick_programs,
                )
                if search in searches:
                    reason = "picked twice"
                elif len(searches) >= calls_left:
                    reason = (
                        f"over the Brief's share of today's calls ({calls_left} left)"
                    )
                else:
                    searches.append(search)
                    continue
                rejected.append(f"{search.route}: {reason}")
    if len(picks) > MAX_PICKS:
        rejected.append(f"Pick {MAX_PICKS + 1} and later: more than {MAX_PICKS} picks")
    return SearchPicks(
        day=day,
        searches=tuple(searches),
        rejected=tuple(rejected),
        brief=brief,
        programs=programs,
    )


def _split(
    origins: list[str], destinations: list[str]
) -> list[tuple[list[str], list[str]]]:
    """The pick's airports as blocks of origins by destinations, each block
    one call of at most MAX_ROUTES airport pairs, in the fewest calls blocks
    of one shape allow. Every pair falls in exactly one block."""
    best = None
    for per_call in range(1, min(len(origins), MAX_ROUTES) + 1):
        destinations_per_call = MAX_ROUTES // per_call
        calls = math.ceil(len(origins) / per_call) * math.ceil(
            len(destinations) / destinations_per_call
        )
        if best is None or calls <= best[0]:
            best = (calls, per_call, destinations_per_call)
    _, per_call, destinations_per_call = best
    return [
        (origins[i : i + per_call], destinations[j : j + destinations_per_call])
        for i in range(0, len(origins), per_call)
        for j in range(0, len(destinations), destinations_per_call)
    ]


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
    if not isinstance(parsed, dict) or not isinstance(parsed.get("picks"), list):
        return None
    return parsed["picks"]


def _airport(code) -> str:
    if not isinstance(code, str):
        raise TypeError("an airport code is text")
    return code.strip().upper()


def _program(name) -> str:
    if not isinstance(name, str):
        raise TypeError("a program name is text")
    return name.strip().lower()


def _codes(values, read) -> list[str]:
    """Each value read, in the model's order, without repeats."""
    if not isinstance(values, (list, tuple)):
        raise TypeError("a list is expected")
    return list(dict.fromkeys(read(v) for v in values))


def _date_range(value) -> tuple[date, date]:
    first, last = value
    return date.fromisoformat(first), date.fromisoformat(last)


def _pick_refusal(
    origins: list[str],
    destinations: list[str],
    pick_programs: frozenset[str],
    brief: Brief,
    programs: frozenset[str],
) -> str | None:
    outside = [a for a in origins if a not in brief.origin_airports]
    if outside:
        return (
            f"{', '.join(outside)} {_is(outside)} outside the Reach at the start "
            f"({_airports(brief.origin, brief.origin_airports)})"
        )
    outside = [a for a in destinations if a not in brief.destination_airports]
    if outside:
        return (
            f"{', '.join(outside)} {_is(outside)} outside the Reach at the "
            f"destination ({_airports(brief.destination, brief.destination_airports)})"
        )
    unreachable = sorted(pick_programs - programs)
    if unreachable:
        return f"no Booking Group's cards transfer to {', '.join(unreachable)}"
    return None


def _is(airports: list[str]) -> str:
    return "is" if len(airports) == 1 else "are"


def _date_refusal(first: date, last: date, brief: Brief) -> str | None:
    if last < first:
        return f"the last date ({last}) is before the first ({first})"
    if first < brief.leave_no_earlier_than:
        return (
            f'{first} is before "leave no earlier than" '
            f"({brief.leave_no_earlier_than})"
        )
    last_day = brief.arrive_by + timedelta(days=brief.arrive_by_stretch_days)
    if last > last_day:
        limit = '"arrive by"'
        if brief.arrive_by_stretch_days:
            limit += " plus its Stretch"
        return f"{last} is after {limit} ({last_day})"
    return None


def _airports(home: str, airports: frozenset[str]) -> str:
    """E.g. "NCE, CDG, FCO, MXP": the Brief's own airport, then the Reach."""
    return ", ".join([home, *sorted(airports - {home})])
