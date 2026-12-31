"""Proposals grouped the way the tab and the alert email show them: by the day
the award flight leaves, then by hub city, then one line per flight.
The grouping and order live here so the two can't disagree."""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from itertools import takewhile

from travel_scout.alert_history import AlertHistory, flight_key
from travel_scout.airports import city_of, km_between
from travel_scout.brief import Brief, Cabin
from travel_scout.money import Money
from travel_scout.proposal import PartKind, PositioningPart, Proposal, proposal_id
from travel_scout.trip_cost import TripCost, trip_cost
from travel_scout.trip_text import card_lines, old_price_notes


@dataclass(frozen=True)
class GroupSeats:
    """What one Booking Group books on a line. Points per seat only, never
    totals."""

    booking_group: str
    cabin: Cabin
    seats: int
    points_per_seat: int
    program: str
    taxes_per_seat: Money | None  # None when the source doesn't say
    was_points_per_seat: int | None  # before a price drop the last alert named


@dataclass(frozen=True)
class LineView:
    """One award flight."""

    proposal_id: str  # to open the Proposal and recheck its seats
    flight_numbers: str | None
    departs_at: str | None  # local time at the hub, e.g. "10:05"
    stops: int
    connections: tuple[str, ...]  # airports where the flight stops, in order
    arrives_at: str | None  # local ISO time where the award flight lands
    lands_in: str  # the airport the award flight lands at
    onward: tuple["PositioningStep", ...]  # from there to the Brief's destination; () if none
    labels: tuple[str, ...]  # e.g. "stretched", "award hop NCE to LHR"
    change: str | None  # what the last alert email said: "New", "price dropped", ...
    groups: tuple[GroupSeats, ...]  # one per Booking Group, in the Brief's order
    seats: tuple[str, ...]  # seats left per cabin and program, e.g. "economy, aeroplan: 6 left, need 6"
    timing: str  # "same day", or "night before" when the trip to the hub starts earlier
    cost: TripCost  # whole trip: card points, cash, extra nights, old prices
    cards: tuple[str, ...] = ()  # e.g. "Ana & Ben · Aeroplan: Chase 56,300 · Amex 70,375"
    old_prices: tuple[str, ...] = ()  # e.g. "last seen Dec 26"


@dataclass(frozen=True)
class PositioningStep:
    """One piece of getting from the Brief's origin to the hub, or from where
    the award flight lands to the destination."""

    kind: PartKind
    origin: str
    destination: str  # for a stay, the same as `origin`
    on: date
    nights: int  # stays only
    cost_per_person: Money | None  # None when no price was found
    labels: tuple[str, ...] = ()  # e.g. "award", "separate tickets", "estimate"
    arrives_at: str | None = None  # local ISO time, flights only, when known


@dataclass(frozen=True)
class CabinBest:
    cabin: Cabin
    points_per_seat: int


@dataclass(frozen=True)
class HubView:
    """The award flights leaving one city on one day."""

    city: str
    airports: tuple[str, ...]
    home: bool  # the city the Brief starts from
    from_city: str  # that city, e.g. "Chicago", for "From Chicago: ..."
    getting_there: tuple[PositioningStep, ...]  # for the top line; () if none
    cost_per_person: Money | None  # getting_there's total; None if any is unknown
    best: tuple[CabinBest, ...]  # lowest points per seat in each cabin, best cabin first
    new_lines: int  # lines the last alert email called New
    lines: tuple[LineView, ...]


@dataclass(frozen=True)
class DayView:
    day: date  # when the award flight leaves
    hubs: tuple[HubView, ...]


CABINS_BEST_FIRST = (Cabin.FIRST, Cabin.BUSINESS, Cabin.PREMIUM_ECONOMY, Cabin.ECONOMY)


def group_by_day(
    proposals: Sequence[Proposal], history: AlertHistory, now: datetime, brief: Brief
) -> tuple[DayView, ...]:
    """Days in date order, hubs in each day in the order above, lines in each
    hub by cabin and then points per seat. Change labels are the ones the
    last alert email gave, as `history` keeps them. Prices are old or not as
    of `now`, when the Planner looks."""
    by_day: dict[date, dict[str, list[Proposal]]] = {}
    for p in proposals:
        by_day.setdefault(p.departs_on, {}).setdefault(city_of(p.origin), []).append(p)
    hops = _hops_paid_either_way(proposals)
    return tuple(
        DayView(
            day=day,
            hubs=tuple(
                _hub(city, found, history, now, brief, hops)
                for city, found in sorted(hubs.items(), key=lambda h: _hub_order(*h, brief))
            ),
        )
        for day, hubs in sorted(by_day.items())
    )


def _hub_order(city: str, proposals: list[Proposal], brief: Brief) -> tuple:
    """Hubs where some Booking Group gets its first-choice cabin first, then
    the Brief's origin city (home), then by distance from the origin. Hubs
    whose distance isn't known come last in their tier, by name. A Brief
    where every group's first choice is economy has one tier."""
    first = {g.label: g.acceptable_cabins[0] for g in brief.booking_groups}
    first_choice = any(
        first.get(c.booking_group) == c.cabin for p in proposals for c in p.choices
    )
    km = _km_from_origin(proposals, brief)
    home = city == city_of(brief.origin)
    return (not first_choice, not home, km is None, km or 0, city)


def _km_from_origin(proposals: list[Proposal], brief: Brief) -> float | None:
    known = [
        km for p in proposals if (km := km_between(brief.origin, p.origin)) is not None
    ]
    return min(known, default=None)


def _hub(
    city: str,
    proposals: list[Proposal],
    history: AlertHistory,
    now: datetime,
    brief: Brief,
    hops: dict[str, tuple[str, ...]],
) -> HubView:
    ordered = sorted(proposals, key=_line_order)
    lines = tuple(_line(p, history, now, hops.get(proposal_id(p), ())) for p in ordered)
    steps = tuple(_step(part, _travelers(ordered[0])) for part in to_hub(ordered[0]))
    return HubView(
        city=city,
        airports=tuple(sorted({p.origin for p in proposals})),
        home=city == city_of(brief.origin),
        from_city=city_of(brief.origin),
        getting_there=steps,
        cost_per_person=_total([s.cost_per_person for s in steps]),
        best=_best(proposals),
        new_lines=sum(line.change == "New" for line in lines),
        lines=lines,
    )


def _best(proposals: list[Proposal]) -> tuple[CabinBest, ...]:
    lowest: dict[Cabin, int] = {}
    for c in (c for p in proposals for c in p.choices):
        lowest[c.cabin] = min(c.points_per_seat, lowest.get(c.cabin, c.points_per_seat))
    return tuple(
        CabinBest(cabin, lowest[cabin]) for cabin in CABINS_BEST_FIRST if cabin in lowest
    )


def to_hub(proposal: Proposal) -> tuple[PositioningPart, ...]:
    """The Positioning before the award flight: everything in travel order
    until the first part that starts where the award flight lands."""
    return tuple(
        takewhile(lambda part: part.origin != proposal.destination, proposal.positioning)
    )


def onward(proposal: Proposal) -> tuple[PositioningPart, ...]:
    """The Positioning after the award flight, from where it lands."""
    return proposal.positioning[len(to_hub(proposal)) :]


def _travelers(proposal: Proposal) -> int:
    return sum(c.seats for c in proposal.choices)


def _step(part: PositioningPart, travelers: int) -> PositioningStep:
    """Positioning costs cover every Traveler; a step shows one person's share."""
    cost = part.cost
    if cost is not None:
        each = (cost.amount / travelers).quantize(Decimal("0.01"))
        cost = Money(each, cost.currency)
    return PositioningStep(
        part.kind,
        part.origin,
        part.destination,
        part.on,
        part.nights,
        cost,
        labels=part.labels,
        arrives_at=part.arrives_at,
    )


def _total(costs: list[Money | None]) -> Money | None:
    if not costs or None in costs or len({c.currency for c in costs}) > 1:
        return None
    return Money(sum(c.amount for c in costs), costs[0].currency)


def _timing(proposal: Proposal) -> str:
    early = any(
        part.kind == PartKind.STAY or part.on < proposal.departs_on
        for part in to_hub(proposal)
    )
    return "night before" if early else "same day"


def _line_order(proposal: Proposal) -> tuple:
    """Every seat's cabin, best first, then points per seat in that order: a
    line with all seats in premium economy comes before a mixed one, and a
    mixed one before all economy."""
    choices = sorted(proposal.choices, key=lambda c: CABINS_BEST_FIRST.index(c.cabin))
    seats = tuple(CABINS_BEST_FIRST.index(c.cabin) for c in choices for _ in range(c.seats))
    return (seats, tuple(c.points_per_seat for c in choices))


def _hops_paid_either_way(proposals: Sequence[Proposal]) -> dict[str, tuple[str, ...]]:
    """By Proposal ID, e.g. "award hop NCE to LHR": for a flight listed more
    than once, the Positioning flights paid one way in one version and the
    other way in another, so the lines can be told apart."""
    versions: dict[str, list[Proposal]] = {}
    for p in proposals:
        versions.setdefault(proposal_id(replace(p, positioning=())), []).append(p)
    labels: dict[str, tuple[str, ...]] = {}
    for found in versions.values():
        if len(found) < 2:
            continue
        paid = [{(h.origin, h.destination): h.choices != () for h in _flights(p)} for p in found]
        differ = {hop for hop in set().union(*paid) if len({kinds.get(hop) for kinds in paid}) > 1}
        for p, kinds in zip(found, paid):
            labels[proposal_id(p)] = tuple(
                f"{'award' if kinds[hop] else 'cash'} hop {hop[0]} to {hop[1]}"
                for hop in kinds
                if hop in differ
            )
    return labels


def _flights(proposal: Proposal) -> list[PositioningPart]:
    return [part for part in proposal.positioning if part.kind == PartKind.FLIGHT]


def _line(
    proposal: Proposal, history: AlertHistory, now: datetime, hops: tuple[str, ...] = ()
) -> LineView:
    p = proposal
    last = history.flights.get(flight_key(p))
    was = last.was_points_per_seat if last else {}
    cost = trip_cost(p, now)
    return LineView(
        proposal_id=proposal_id(p),
        flight_numbers=p.flight_numbers,
        departs_at=_time(p.departs_at),
        stops=p.stops,
        connections=p.connections,
        arrives_at=p.arrives_at,
        lands_in=p.destination,
        onward=tuple(_step(part, _travelers(p)) for part in onward(p)),
        labels=p.labels + hops,
        change=last.change if last else None,
        groups=tuple(
            GroupSeats(
                booking_group=c.booking_group,
                cabin=c.cabin,
                seats=c.seats,
                points_per_seat=c.points_per_seat,
                program=c.program,
                taxes_per_seat=c.taxes_per_seat,
                was_points_per_seat=was.get(c.booking_group),
            )
            for c in p.choices
        ),
        seats=tuple(count.text for count in p.seats),
        timing=_timing(p),
        cost=cost,
        cards=card_lines(cost),
        old_prices=old_price_notes(cost),
    )


def _time(local: str | None) -> str | None:
    return local[11:16] if local else None
