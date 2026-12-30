"""Words for what a whole trip costs, shared by the Proposals tab and the alert
email so the two say the same thing: card points per card, cash or why it's
unknown, extra nights and prices last seen long ago."""

from datetime import date

from travel_scout.trip_cost import TripCost

PROGRAM_NAMES = {
    # the award source's name for a Loyalty Program -> the name people use;
    # one missing here shows as the source names it
    "aeromexico": "Aeromexico",
    "aeroplan": "Aeroplan",
    "alaska": "Alaska",
    "american": "AAdvantage",
    "azul": "Azul",
    "british": "British Airways",
    "connectmiles": "ConnectMiles",
    "delta": "Delta",
    "emirates": "Emirates",
    "ethiopian": "Ethiopian",
    "etihad": "Etihad",
    "eurobonus": "EuroBonus",
    "finnair": "Finnair",
    "flyingblue": "Flying Blue",
    "iberia": "Iberia",
    "jetblue": "JetBlue",
    "lifemiles": "LifeMiles",
    "lufthansa": "Miles & More",
    "qantas": "Qantas",
    "qatar": "Qatar",
    "saudia": "Saudia",
    "singapore": "KrisFlyer",
    "smiles": "Smiles",
    "turkish": "Turkish",
    "united": "United",
    "velocity": "Velocity",
    "virginatlantic": "Virgin Atlantic",
}


def program_name(program: str) -> str:
    return PROGRAM_NAMES.get(program, program)


def card_lines(cost: TripCost) -> tuple[str, ...]:
    """One line per Booking Group and Loyalty Program, e.g.
    "Ana & Ben · Aeroplan: Chase 56,300 · Amex 70,375", cheapest card first.
    The group is named only when the trip has more than one. Groups whose
    line would read the same share it: "Ana & Ben, Cleo & Dev · ... each"."""
    totals: dict[tuple[str, str], dict[str, int]] = {}
    for part in cost.card_points:
        cards = totals.setdefault((part.booking_group, part.program), {})
        for c in part.cards:
            cards[c.card.value] = cards.get(c.card.value, 0) + c.points
    shared: dict[str, list[str]] = {}
    for (group, program), cards in totals.items():
        shared.setdefault(f"{program_name(program)}: {_cards(cards)}", []).append(group)
    if len({group for group, _ in totals}) <= 1:
        return tuple(shared)
    return tuple(
        f"{', '.join(groups)} · {text}{_each(text, groups)}" for text, groups in shared.items()
    )


def _each(text: str, groups: list[str]) -> str:
    """Several groups paying the same amount each; not when none can pay."""
    return " each" if len(groups) > 1 and not text.endswith(NO_CARD) else ""


NO_CARD = "no card transfers there"


def _cards(cards: dict[str, int]) -> str:
    if not cards:
        return NO_CARD
    ordered = sorted(cards.items(), key=lambda c: c[1])
    return " · ".join(f"{card} {points:,}" for card, points in ordered)


def price_text(cost: TripCost) -> str:
    """E.g. "187,634 card points + $840", on each group's best card. Unknown
    cash says what is unknown; it is never $0."""
    if cost.best_card_points is None:
        unreached = dict.fromkeys(program_name(p.program) for p in cost.card_points if not p.cards)
        points = f"card points unknown: no card transfers to {' or '.join(unreached)}"
    else:
        points = f"{cost.best_card_points:,} card points"
    if cost.cash_usd is None:
        cash = f"cash unknown: {cost.cash_unknown}"
    else:
        cash = f"${cost.cash_usd:,.0f}"
    return f"{points} + {cash}"


def nights_text(cost: TripCost) -> str | None:
    """E.g. "+1 night": nights away the trip wouldn't otherwise need."""
    if not cost.nights:
        return None
    return f"+{cost.nights} {'night' if cost.nights == 1 else 'nights'}"


def old_price_notes(cost: TripCost) -> tuple[str, ...]:
    """E.g. "last seen Dec 26" for the award flight, or "JFK to LAX flight on
    Sun 18 Jul 2027: last seen Dec 26" for an award Positioning leg."""
    notes = []
    for old in cost.old_prices:
        seen = f"last seen {old.last_seen:%b} {old.last_seen.day}"
        notes.append(f"{old.leg}: {seen}" if old.leg else seen)
    return tuple(dict.fromkeys(notes))


def day_text(day: date) -> str:
    """E.g. "Sun, Jul 18"."""
    return f"{day:%a, %b} {day.day}"


def date_span(first: date, last: date) -> str:
    """"Jul 17", "Jul 17-18" or "Jul 31-Aug 1"."""
    start = f"{first:%b} {first.day}"
    if last == first:
        return start
    if last.month == first.month:
        return f"{start}-{last.day}"
    return f"{start}-{last:%b} {last.day}"
