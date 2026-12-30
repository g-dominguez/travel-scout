"""The picks as the Proposals tab and the alert email show them, in the same
words: a card per pick and the trade line between them. See #38, decisions
2-4, 6 and 8."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime

from travel_scout.brief import Brief
from travel_scout.proposal import PartKind, Proposal, proposal_id
from travel_scout.proposal_days import city_of, onward, to_hub
from travel_scout.proposal_picks import Pick, Trade, picks
from travel_scout.trip_text import (
    card_lines,
    date_span,
    day_text,
    nights_text,
    old_price_notes,
    price_text,
)


@dataclass(frozen=True)
class PickView:
    title: str  # "Fewest points", "Least cash", or "Fewest points and least cash"
    proposal_id: str  # to open the Proposal
    day: date  # the award flight's day, for the link into the tab
    hub: str  # the award flight's city, for the link into the tab
    route: str  # e.g. "NCE → CDG → JFK → LAX"
    dates: str  # first travel day to the last, e.g. "Jul 17-18"
    flight: str  # e.g. "XX200 CDG to JFK, Sun, Jul 18, 10:00"
    price: str  # e.g. "187,634 card points + $840, whole trip"
    notes: tuple[str, ...]  # "+1 night", the cabins when not first choice, old prices
    cards: tuple[str, ...]  # what each Booking Group pays from each card


@dataclass(frozen=True)
class PicksView:
    picks: tuple[PickView, ...] = ()  # Fewest points first; one when it wins both
    trade: str | None = None  # e.g. "Least cash: 30,000 more points, saves $450"


NO_PICKS_VIEW = PicksView()


def picks_view(proposals: Sequence[Proposal], brief: Brief, now: datetime) -> PicksView:
    chosen = picks(proposals, brief, now)
    by_id = {proposal_id(p): p for p in proposals}
    shown = []
    if chosen.fewest_points:
        # Least cash is only left empty for the same Proposal when this one's
        # cash is known; otherwise no Proposal had known cash.
        both = chosen.least_cash is None and chosen.fewest_points.cost.cash_usd is not None
        title = "Fewest points and least cash" if both else "Fewest points"
        shown.append(_view(title, chosen.fewest_points, by_id))
    if chosen.least_cash:
        shown.append(_view("Least cash", chosen.least_cash, by_id))
    return PicksView(tuple(shown), _trade(chosen.trade))


def _trade(trade: Trade | None) -> str | None:
    if trade is None:
        return None
    points = f"{trade.more_points:,} more points" if trade.more_points else "same points"
    cash = f"saves ${trade.saves_usd:,.0f}" if trade.saves_usd else "same cash"
    return f"Least cash: {points}, {cash}"


def _view(title: str, pick: Pick, by_id: dict[str, Proposal]) -> PickView:
    p = by_id[pick.proposal_id]
    cost = pick.cost
    notes = [nights_text(cost), pick.cabins and f"cabins: {pick.cabins}", *old_price_notes(cost)]
    departs = f", {p.departs_at[11:16]}" if p.departs_at else ""
    return PickView(
        title=title,
        proposal_id=pick.proposal_id,
        day=p.departs_on,
        hub=city_of(p.origin),
        route=_route(p),
        dates=date_span(*_first_and_last_day(p)),
        flight=(
            f"{p.flight_numbers or 'Award flight'} {p.origin} to {p.destination}, "
            f"{day_text(p.departs_on)}{departs}"
        ),
        price=f"{price_text(cost)}, whole trip",
        notes=tuple(n for n in notes if n),
        cards=card_lines(cost),
    )


def _route(p: Proposal) -> str:
    """Every airport or station the trip passes, in order."""
    legs = [*_rides(to_hub(p)), (p.origin, p.destination), *_rides(onward(p))]
    stops: list[str] = []
    for place in (place for leg in legs for place in leg):
        if not stops or stops[-1] != place:
            stops.append(place)
    return " → ".join(stops)


def _rides(parts) -> list[tuple[str, str]]:
    return [(x.origin, x.destination) for x in parts if x.kind != PartKind.STAY]


def _first_and_last_day(p: Proposal) -> tuple[date, date]:
    days = [p.departs_on, *(x.on for x in p.positioning)]
    landings = (p.arrives_at, *(x.arrives_at for x in p.positioning))
    days += [date.fromisoformat(t[:10]) for t in landings if t]
    return min(days), max(days)
