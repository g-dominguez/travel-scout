"""The alert email and weekly summary text: Proposals grouped by the day the
award flight leaves Europe, then by hub city, as the Proposals tab shows them.
Plain text, short lines, for reading on a phone. Points per seat only, never
totals: each Traveler pays their own."""

from collections.abc import Sequence
from urllib.parse import urlencode

from travel_scout.brief import Cabin
from travel_scout.money import Money
from travel_scout.proposal import PartKind
from travel_scout.proposal_days import (
    DayView,
    GroupSeats,
    HubView,
    LineView,
    PositioningStep,
)

CABIN_SHORT = {
    Cabin.FIRST: "First",
    Cabin.BUSINESS: "Biz",
    Cabin.PREMIUM_ECONOMY: "PE",
    Cabin.ECONOMY: "Eco",
}

CHANGE_LABELS = {
    # what the alert decider calls a change -> what the email says
    "New": "New",
    "price dropped": "Price dropped",
    "back in availability": "Back",
    "seats running low": "Seats running low",
}

HIDDEN_CHANGES = {
    # the same changes, counted on the "+N more" link
    "New": "new",
    "price dropped": "price dropped",
    "back in availability": "back",
    "seats running low": "low on seats",
}

TOP = 3  # lines shown per hub; the rest are a link to the tab


def alert_subject(changes: int, route: str, days: Sequence[DayView]) -> str:
    """E.g. "Travel Scout: 2 changes, NCE to LAX, Jul 17-18"."""
    counted = f"{changes} change{'' if changes == 1 else 's'}"
    return f"Travel Scout: {counted}, {route}, {_days(days)}"


def _days(days: Sequence[DayView]) -> str:
    """"Jul 17", "Jul 17-18" or "Jul 31-Aug 1"."""
    first, last = days[0].day, days[-1].day
    start = f"{first:%b} {first.day}"
    if last == first:
        return start
    if last.month == first.month:
        return f"{start}-{last.day}"
    return f"{start}-{last:%b} {last.day}"


def grouped_text(days: Sequence[DayView], thread_link: str) -> str:
    return "\n\n".join(_day(d, thread_link) for d in days)


def _day(day: DayView, thread_link: str) -> str:
    heading = f"Leaves Europe {day.day.strftime('%a, %b')} {day.day.day}"
    return "\n\n".join([heading, *(_hub(day, h, thread_link) for h in day.hubs)])


def _hub(day: DayView, hub: HubView, thread_link: str) -> str:
    parts = [_hub_header(hub), *(_line(line) for line in hub.lines[:TOP])]
    rest = hub.lines[TOP:]
    if rest:
        parts.append(f"+{len(rest)} more in {hub.city}{_hidden(rest)}: {_tab_link(day, hub, thread_link)}")
    return "\n\n".join(parts)


def _hub_header(hub: HubView) -> str:
    """E.g. "Paris: flight NCE to CDG, 1 night in CDG · $150 per person". The
    way there is the top line's; a hub with none is just its name."""
    if not hub.getting_there:
        return hub.city
    how = ", ".join(_step(s) for s in hub.getting_there)
    cost = (
        f"{_money(hub.cost_per_person)} per person"
        if hub.cost_per_person is not None
        else "price unknown"
    )
    return f"{hub.city}: {how} · {cost}"


def _step(step: PositioningStep) -> str:
    if step.kind == PartKind.STAY:
        return f"{step.nights} {'night' if step.nights == 1 else 'nights'} in {step.origin}"
    return f"{step.kind.value} {step.origin} to {step.destination}"


def _hidden(lines: Sequence[LineView]) -> str:
    """E.g. " (2 new, 1 back)" for the changed lines past the top 3."""
    changes = [line.change for line in lines if line.change]
    counted = [
        f"{changes.count(change)} {HIDDEN_CHANGES.get(change, change)}"
        for change in dict.fromkeys(changes)
    ]
    return f" ({', '.join(counted)})" if counted else ""


def _tab_link(day: DayView, hub: HubView, thread_link: str) -> str:
    """The Proposals tab with this day chosen and this hub open."""
    return f"{thread_link}?{urlencode({'day': day.day.isoformat(), 'hub': hub.city})}"


def _line(line: LineView) -> str:
    """E.g.
    10:05 XX100 to LAX · New
    PE 55k + $100 per seat
    nonstop · aeroplan · same day
    """
    top = f"{line.departs_at or '--:--'} {line.flight_numbers or 'Flight'} to {line.lands_in}"
    if line.change:
        top += f" · {CHANGE_LABELS.get(line.change, line.change)}"
    mixed = len(line.groups) > 1
    groups = [
        (f"{g.booking_group}: " if mixed else "") + _group_price(g) for g in line.groups
    ]
    seats = list(line.seats) if line.change == "seats running low" else []
    programs = ", ".join(dict.fromkeys(g.program for g in line.groups))
    details = " · ".join([_stops(line), programs, line.timing, *line.labels])
    return "\n".join([top, *groups, *seats, details])


def _group_price(g: GroupSeats) -> str:
    """E.g. "PE 50k + $100 per seat (was 55k)"."""
    text = f"{CABIN_SHORT[g.cabin]} {_points(g.points_per_seat)}"
    if g.taxes_per_seat is not None:
        text += f" + {_money(g.taxes_per_seat)}"
    text += " per seat"
    if g.was_points_per_seat is not None and g.was_points_per_seat != g.points_per_seat:
        text += f" (was {_points(g.was_points_per_seat)})"
    return text


def _stops(line: LineView) -> str:
    if line.stops == 0:
        return "nonstop"
    via = f" via {', '.join(line.connections)}" if line.connections else ""
    return f"{line.stops} {'stop' if line.stops == 1 else 'stops'}{via}"


def _points(n: int) -> str:
    """53,000 -> "53k"; 52,500 -> "52.5k"."""
    k = n / 1000
    return f"{k:g}k"


def _money(m: Money) -> str:
    """Whole units: "$100", "95 EUR"."""
    amount = f"{m.amount:,.0f}"
    return f"${amount}" if m.currency == "USD" else f"{amount} {m.currency}"
