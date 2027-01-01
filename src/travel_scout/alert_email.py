"""The alert email and weekly summary text: Proposals grouped by the day the
award flight leaves, then by hub city, as the Proposals tab shows them.
Plain text, short lines, for reading on a phone. Airline points are per seat;
card points are each Booking Group's for the whole trip, as each group pays
from its own cards. The picks come first."""

from collections.abc import Sequence
from datetime import date
from urllib.parse import urlencode

from travel_scout.brief import Cabin
from travel_scout.money import Money
from travel_scout.proposal import PartKind
from travel_scout.picks_view import PicksView
from travel_scout.proposal_days import (
    DayView,
    GroupSeats,
    HubView,
    LineView,
    PositioningStep,
)
from travel_scout.trip_text import PROGRAM_NAMES, date_span

__all__ = ["PROGRAM_NAMES", "alert_subject", "alert_text", "grouped_text"]

CABIN_SHORT = {
    Cabin.FIRST: "First",
    Cabin.BUSINESS: "Biz",
    Cabin.PREMIUM_ECONOMY: "PE",
    Cabin.ECONOMY: "Eco",
}

CHANGE_TAGS = {
    # what the alert decider calls a change -> the tag at the end of the line
    "New": "★ NEW",
    "price dropped": "▼ PRICE DROPPED",  # "▼ WAS 55k" when the points dropped
    "back in availability": "↺ BACK",
    "seats running low": "⚠ FEW SEATS",
}

CHANGE_COUNTS = {
    # what the alert decider calls a change -> how it's counted, one and many,
    # in this order
    "New": ("new", "new"),
    "price dropped": ("price drop", "price drops"),
    "back in availability": ("back", "back"),
    "seats running low": ("low on seats", "low on seats"),
}

TOP = 3  # lines shown per hub; the rest are a link to the tab


def alert_subject(changes: int, route: str, days: Sequence[DayView]) -> str:
    """E.g. "Travel Scout: 2 changes, NCE to LAX, Jul 17-18"."""
    counted = f"{changes} change{'' if changes == 1 else 's'}"
    return f"Travel Scout: {counted}, {route}, {_days(days)}"


def _days(days: Sequence[DayView]) -> str:
    """"Jul 17", "Jul 17-18" or "Jul 31-Aug 1"."""
    return date_span(days[0].day, days[-1].day)


def alert_text(days: Sequence[DayView], picks: PicksView, thread_link: str) -> str:
    """What changed, on top, so the email can be read in one screen: the
    count, the picks, then per day and hub; then every day in full."""
    changes = [line.change for line in _lines(days) if line.change]
    counted = f"{len(changes)} change{'' if len(changes) == 1 else 's'}: {_count(changes)}."
    note, leave_out = _note(days)
    head = "\n".join([counted, note, f"Top {TOP} per city; the rest are in the app."])
    return "\n\n".join([
        head,
        *_picks(picks, thread_link),
        _what_changed(days),
        *(_day(d, thread_link, leave_out) for d in days),
    ])


def grouped_text(days: Sequence[DayView], picks: PicksView, thread_link: str) -> str:
    """The weekly summary's: the picks, a note on how to read it, then the
    days."""
    note, leave_out = _note(days)
    return "\n\n".join(
        [*_picks(picks, thread_link), note, *(_day(d, thread_link, leave_out) for d in days)]
    )


def _picks(picks: PicksView, thread_link: str) -> list[str]:
    """E.g.
    PICKS
    Fewest points
       NCE → CDG → JFK → LAX · Jul 17-18
       187,634 card points + $840, whole trip
       XX200 CDG to JFK, Sun, Jul 18, 10:00
       +1 night
       Ana & Ben · Aeroplan: Chase 56,300 · Amex 70,375
       <link to its day and hub in the tab>

    ↕ Least cash: 49,033 more points, saves $600

    Least cash
       ...
    Nothing when there are no picks."""
    if not picks.picks:
        return []
    cards = []
    for pick in picks.picks:
        link = _tab_link(pick.day, pick.hub, thread_link)
        rows = [
            f"{pick.route} · {pick.dates}",
            pick.price,
            pick.flight,
            *([" · ".join(pick.notes)] if pick.notes else []),
            *pick.cards,
            link,
        ]
        cards.append("\n".join([pick.title, *(f"   {row}" for row in rows)]))
    cards[0] = f"PICKS\n{cards[0]}"
    if picks.trade:
        cards.insert(1, f"↕ {picks.trade}")
    return cards


SEPARATE_TICKETS = "separate tickets"


def _note(days: Sequence[DayView]) -> tuple[str, set[str]]:
    """A label every Proposal has ("separate tickets") is said once in the
    note, and left off the lines."""
    lines = _lines(days)
    cards = "\nCard points are each Booking Group's, for the whole trip." if lines else ""
    if lines and all(SEPARATE_TICKETS in line.labels for line in lines):
        return (
            f"Points are per seat; every Proposal is separate tickets.{cards}",
            {SEPARATE_TICKETS},
        )
    return f"Points are per seat.{cards}", set()


def _lines(days: Sequence[DayView]) -> list[LineView]:
    return [line for d in days for h in d.hubs for line in h.lines]


def _what_changed(days: Sequence[DayView]) -> str:
    """E.g.
    WHAT CHANGED
    Sat, Jul 17
      Paris: 1 new · best PE 50k
    Sun, Jul 18: nothing changed
    """
    parts = ["WHAT CHANGED"]
    for day in days:
        name = f"{day.day.strftime('%a, %b')} {day.day.day}"
        changed = [
            f"  {hub.city}: {_count([x.change for x in hub.lines if x.change])} · best {_best(hub)}"
            for hub in day.hubs
            if any(x.change for x in hub.lines)
        ]
        parts.extend([name, *changed] if changed else [f"{name}: nothing changed"])
    return "\n".join(parts)


def _best(hub: HubView) -> str:
    """The hub's lowest points per seat in its top line's cabin (lines come
    ranked by the Brief's cabin preference), changed or not."""
    cabin = hub.lines[0].groups[0].cabin
    points = min(g.points_per_seat for x in hub.lines for g in x.groups if g.cabin == cabin)
    return f"{CABIN_SHORT[cabin]} {_points(points)}"


def _count(changes: Sequence[str]) -> str:
    """E.g. "2 new, 1 price drop", in a fixed order."""
    order = [*CHANGE_COUNTS, *(c for c in dict.fromkeys(changes) if c not in CHANGE_COUNTS)]
    counted = []
    for change in order:
        n = changes.count(change)
        if n:
            one, many = CHANGE_COUNTS.get(change, (change, change))
            counted.append(f"{n} {one if n == 1 else many}")
    return ", ".join(counted)


RULE = "━" * 20


def _day(day: DayView, thread_link: str, leave_out: set[str]) -> str:
    """A ruled, uppercase heading, so a day never looks like a hub."""
    name = f"{day.day.strftime('%a, %b')} {day.day.day}".upper()
    heading = f"{RULE}\n{name}\n{RULE}"
    return "\n\n".join([heading, *(_hub(day, h, thread_link, leave_out) for h in day.hubs)])


def _hub(day: DayView, hub: HubView, thread_link: str, leave_out: set[str]) -> str:
    parts = [_hub_header(hub), *(_line(line, leave_out) for line in hub.lines[:TOP])]
    rest = hub.lines[TOP:]
    if rest:
        parts.append(
            f"   +{len(rest)} more in {hub.city}{_hidden(rest)}:\n"
            f"   {_tab_link(day.day, hub.city, thread_link)}"
        )
    return "\n\n".join(parts)


def _hub_header(hub: HubView) -> str:
    """E.g.
    ▸ PARIS
       flight NCE to CDG, 1 night in CDG, $150/person
    The way there is the top line's. The Brief's origin city is home; another hub without one
    had no Positioning found."""
    name = f"▸ {hub.city.upper()}"
    if not hub.getting_there:
        return f"{name}\n   {'leave from home' if hub.home else 'way there not found'}"
    how = ", ".join(_step(s) for s in hub.getting_there)
    cost = (
        f"{_money(hub.cost_per_person)}/person"
        if hub.cost_per_person is not None
        else "price unknown"
    )
    return f"{name}\n   {how}, {cost}"


def _step(step: PositioningStep) -> str:
    if step.kind == PartKind.STAY:
        return f"{step.nights} {'night' if step.nights == 1 else 'nights'} in {step.origin}"
    return f"{step.kind.value} {step.origin} to {step.destination}"


def _hidden(lines: Sequence[LineView]) -> str:
    """E.g. " (2 new, 1 back)" for the changed lines past the top 3."""
    changes = [line.change for line in lines if line.change]
    return f" ({_count(changes)})" if changes else ""


def _tab_link(day: date, hub: str, thread_link: str) -> str:
    """The Proposals tab with this day chosen and this hub open. The thread
    link already carries the Brief in its query (?scout=…), so these join it."""
    joiner = "&" if "?" in thread_link else "?"
    return f"{thread_link}{joiner}{urlencode({'day': day.isoformat(), 'hub': hub})}"


def _line(line: LineView, leave_out: set[str]) -> str:
    """E.g.
    10:05  XX100 to LAX  ★ NEW
       PE 55k + $100 · all 6 seats
       nonstop · Aeroplan · same day
       Ana & Ben · Aeroplan: Chase 110,000 · Amex 137,500
    """
    top = f"{line.departs_at or '--:--'}  {line.flight_numbers or 'Flight'} to {line.lands_in}"
    if line.change:
        top += f"  {_tag(line)}"
    groups = _price_lines(line.groups)
    seats = list(line.seats) if line.change == "seats running low" else []
    programs = ", ".join(dict.fromkeys(PROGRAM_NAMES.get(g.program, g.program) for g in line.groups))
    labels = [x for x in line.labels if x not in leave_out]
    details = " · ".join([_stops(line), programs, line.timing, *labels, *line.old_prices])
    return "\n".join(
        [top, *groups, *(f"   {s}" for s in seats), f"   {details}", *(f"   {c}" for c in line.cards)]
    )


def _tag(line: LineView) -> str:
    if line.change == "price dropped":
        was = [
            g.was_points_per_seat
            for g in line.groups
            if g.was_points_per_seat is not None and g.was_points_per_seat != g.points_per_seat
        ]
        if was:
            return f"▼ WAS {_points(was[0])}"
    return CHANGE_TAGS.get(line.change or "", line.change or "")


def _price_lines(groups: Sequence[GroupSeats]) -> list[str]:
    """One line per distinct price, with how many seats pay it, e.g.
    "   PE 50k + $100 · all 6 seats" or "   Eco 30k · 2 seats". Booking Groups
    paying the same price share a line."""
    seats: dict[str, int] = {}
    for g in groups:
        price = _group_price(g)
        seats[price] = seats.get(price, 0) + g.seats
    if len(seats) == 1:
        [(price, n)] = seats.items()
        return [f"   {price} · all {n} seats"]
    return [f"   {price} · {n} {'seat' if n == 1 else 'seats'}" for price, n in seats.items()]


def _group_price(g: GroupSeats) -> str:
    """E.g. "PE 50k + $100"."""
    text = f"{CABIN_SHORT[g.cabin]} {_points(g.points_per_seat)}"
    if g.taxes_per_seat is not None:
        text += f" + {_money(g.taxes_per_seat)}"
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
