"""The Proposal builder: plain code that turns award seats into ranked,
labeled Proposals for a Brief. No model is involved in these rules."""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from travel_scout.brief import BookingGroup, Brief, Cabin, PointsLimit
from travel_scout.ports import AwardSeat
from travel_scout.proposal import (
    CheaperCabin,
    GroupChoice,
    PartKind,
    PositioningPart,
    Proposal,
    SeatCount,
)

SEPARATE_TICKETS = "separate tickets"
from travel_scout.transfer_partners import TransferPartnerList


@dataclass(frozen=True)
class BuiltProposals:
    proposals: tuple[Proposal, ...]  # best first
    warnings: tuple[str, ...] = ()


def build_proposals(
    brief: Brief,
    award_seats: list[AwardSeat],
    transfer_partners: TransferPartnerList,
    today: date,
) -> BuiltProposals:
    """Award Proposals, before any Positioning is priced. A flight that lands
    after "arrive by" plus its Stretch is never proposed."""
    last_day = brief.arrive_by + timedelta(days=brief.arrive_by_stretch_days)
    in_time = [s for s in award_seats if _landing_day(s) <= last_day]
    proposals = []
    for choices, picked in _picks(brief, in_time, transfer_partners):
        first = picked[0]
        proposal = Proposal(
            origin=first.origin,
            destination=first.destination,
            departs_on=first.departs_on,
            choices=tuple(choices),
            departs_at=first.departs_at,
            arrives_at=first.arrives_at,
            flight_numbers=first.flight_numbers,
            stops=first.stops,
            connections=first.connections,
            seats=_seat_counts(brief.booking_groups, picked),
            airlines=first.airlines,
        )
        proposals.append(_labeled(brief, proposal))
    # Positioning isn't priced yet, so only a Proposal that needs none can
    # be sure to cost less cash in the end.
    kept = [
        p
        for p in proposals
        if not any(_beats(o, p) for o in proposals if not needs_positioning(brief, o))
    ]
    warning = transfer_partners.staleness_warning(today)
    return BuiltProposals(
        proposals=tuple(sorted(kept, key=_order)),
        warnings=(warning,) if warning else (),
    )


def with_positioning(
    brief: Brief,
    built: BuiltProposals,
    positioning: Mapping[int, Sequence[tuple[PositioningPart, ...]]],
) -> BuiltProposals:
    """The Proposals with their Positioning added, keyed by place in
    `built.proposals`: one Proposal for each way to do it given. Labels and
    Cash Limit status now count it, and a Proposal beaten on both points and
    cash, Positioning included, is dropped."""
    proposals = [
        _labeled(brief, replace(p, positioning=parts))
        for i, p in enumerate(built.proposals)
        for parts in positioning.get(i, (p.positioning,))
    ]
    kept = [p for p in proposals if not any(_beats(o, p) for o in proposals)]
    return BuiltProposals(tuple(sorted(kept, key=_order)), built.warnings)


def award_choices(
    brief: Brief, award_seats: list[AwardSeat], transfer_partners: TransferPartnerList
) -> list[tuple[list[GroupChoice], AwardSeat]]:
    """For each flight every Booking Group can book, what each group books,
    with one of the flight's seats for its details."""
    return [
        (choices, picked[0])
        for choices, picked in _picks(brief, award_seats, transfer_partners)
    ]


def _picks(
    brief: Brief, award_seats: list[AwardSeat], transfer_partners: TransferPartnerList
) -> list[tuple[list[GroupChoice], list[AwardSeat]]]:
    """For each flight every Booking Group can book, what each group books
    and the seat it books, in Booking Group order."""
    found = []
    for flight_seats in _by_flight(award_seats).values():
        options = [
            _options(brief, group, flight_seats, transfer_partners)
            for group in brief.booking_groups
        ]
        picked = _first_that_fits(brief.booking_groups, options)
        if picked is None:
            continue
        choices = [
            GroupChoice(
                booking_group=group.label,
                cabin=seat.cabin,
                program=seat.program,
                points_per_seat=seat.points_per_seat,
                taxes_per_seat=seat.taxes_per_seat,
                seats=len(group.travelers),
                cheaper=_cheaper_cabin(brief.booking_groups, picked, options, index),
                transfers=transfer_partners.transfers_to(seat.program, group.card_programs),
                mixed_cabin_pct=seat.mixed_cabin_pct,
                last_seen=seat.last_seen,
                booking_link=seat.booking_link,
            )
            for index, (group, seat) in enumerate(zip(brief.booking_groups, picked))
        ]
        found.append((choices, picked))
    return found


def _landing_day(flight: AwardSeat | Proposal) -> date:
    """The local day the flight lands. The departure day when the source gave
    no arrival time."""
    if flight.arrives_at:
        return date.fromisoformat(flight.arrives_at[:10])
    return flight.departs_on


def needs_positioning(brief: Brief, proposal: Proposal) -> bool:
    """True when the award flight doesn't start at the Brief's starting point
    or doesn't end at its destination."""
    return (proposal.origin, proposal.destination) != (brief.origin, brief.destination)


def _by_flight(award_seats: list[AwardSeat]) -> dict[tuple, list[AwardSeat]]:
    """Seats grouped by the flights they are on. Seats with no flight numbers
    can't be matched across programs, so each program's stay apart."""
    flights: dict[tuple, list[AwardSeat]] = defaultdict(list)
    for seat in award_seats:
        key = (seat.origin, seat.destination, seat.departs_on, seat.departs_at)
        if seat.flight_numbers:
            key += (seat.flight_numbers,)
        else:
            key += (None, seat.program, seat.airlines)
        flights[key].append(seat)
    return flights


def _options(
    brief: Brief,
    group: BookingGroup,
    flight_seats: list[AwardSeat],
    transfer_partners: TransferPartnerList,
) -> list[AwardSeat]:
    """The seats the group may book on this flight, best first: in an
    Acceptable Cabin, through a program its cards reach, within the Points
    Limit or its Stretch. Ordered by cabin preference, then points."""
    programs = transfer_partners.programs_for(group.card_programs)
    options = []
    for cabin in group.acceptable_cabins:
        limit = brief.points_limits[cabin]
        usable = [
            s
            for s in flight_seats
            if s.cabin == cabin
            and s.program in programs
            and s.points_per_seat <= limit.points + limit.stretch
        ]
        options.extend(sorted(usable, key=lambda s: s.points_per_seat))
    return options


def _first_that_fits(
    groups: tuple[BookingGroup, ...], options: list[list[AwardSeat]]
) -> list[AwardSeat] | None:
    """The best seat for each group, earlier groups first, such that groups
    booking the same seats don't need more than are left. None if no way fits."""
    picked: list[AwardSeat] = []

    def fits(seat: AwardSeat, travelers: int) -> bool:
        if seat.seats_left is None:  # the source doesn't say: assume it fits
            return True
        taken = sum(len(g.travelers) for g, s in zip(groups, picked) if s is seat)
        return taken + travelers <= seat.seats_left

    def place(index: int) -> bool:
        if index == len(groups):
            return True
        for seat in options[index]:
            if fits(seat, len(groups[index].travelers)):
                picked.append(seat)
                if place(index + 1):
                    return True
                picked.pop()
        return False

    return picked if place(0) else None


def _cheaper_cabin(
    groups: tuple[BookingGroup, ...],
    picked: list[AwardSeat],
    options: list[list[AwardSeat]],
    index: int,
) -> CheaperCabin | None:
    """The cheapest seat in another of the group's Acceptable Cabins that costs
    fewer points than its pick and still fits alongside the other groups."""
    mine = picked[index]
    travelers = len(groups[index].travelers)
    for seat in sorted(options[index], key=lambda s: s.points_per_seat):
        if seat.cabin == mine.cabin or seat.points_per_seat >= mine.points_per_seat:
            continue
        others = sum(
            len(g.travelers)
            for i, (g, s) in enumerate(zip(groups, picked))
            if i != index and s is seat
        )
        if seat.seats_left is None or others + travelers <= seat.seats_left:
            return CheaperCabin(seat.cabin, seat.program, seat.points_per_seat)
    return None


def _seat_counts(
    groups: tuple[BookingGroup, ...], picked: list[AwardSeat]
) -> tuple[SeatCount, ...]:
    """Seats left against seats needed, for each seat booked, in the order
    the groups first book it."""
    needed: dict[int, int] = {}
    seats: dict[int, AwardSeat] = {}
    for group, seat in zip(groups, picked):
        needed[id(seat)] = needed.get(id(seat), 0) + len(group.travelers)
        seats[id(seat)] = seat
    return tuple(
        SeatCount(seat.cabin, seat.program, seat.seats_left, needed[key])
        for key, seat in seats.items()
    )


def _order(proposal: Proposal) -> tuple:
    """Fewest points first. On equal points, less cash, then fewer stops.
    Cash that is unknown or not in USD sorts after cash in USD."""
    cash = proposal.cash
    usd = cash.amount if cash and cash.currency == "USD" else Decimal("Infinity")
    return (proposal.points, usd, proposal.stops)


def _beats(one: Proposal, other: Proposal) -> bool:
    """True when `one` costs fewer points and less cash than `other`. Cash
    that is unknown, or in different currencies, can't be compared."""
    one_cash, other_cash = one.cash, other.cash
    if one_cash is None or other_cash is None:
        return False
    if one_cash.currency != other_cash.currency:
        return False
    return one.points < other.points and one_cash.amount < other_cash.amount


def _labeled(brief: Brief, proposal: Proposal) -> Proposal:
    return replace(
        proposal,
        labels=_labels(brief, proposal),
        cash_limit_status=_cash_limit_status(brief, proposal),
    )


def _usd(proposal: Proposal) -> Decimal | None:
    """Cash for every Traveler in USD, or None if that can't be told."""
    cash = proposal.cash
    return cash.amount if cash and cash.currency == "USD" else None


def _labels(brief: Brief, proposal: Proposal) -> tuple[str, ...]:
    labels = []
    choices = proposal.choices + tuple(
        c for part in proposal.positioning for c in part.choices
    )
    last_day = _landing_day(proposal)
    for part in proposal.positioning:
        if part.kind != PartKind.STAY:
            last_day = part.on
    if any(c.points_per_seat > brief.points_limits[c.cabin].points for c in choices) or (
        last_day > brief.arrive_by
    ):
        labels.append("stretched")
    if any(SEPARATE_TICKETS in part.labels for part in proposal.positioning):
        labels.append(SEPARATE_TICKETS)
    cash = _usd(proposal)
    if brief.cash_limit and cash is not None and cash > brief.cash_limit.usd:
        labels.append("over Cash Limit")
    return tuple(labels)


def _cash_limit_status(brief: Brief, proposal: Proposal) -> str | None:
    """How the cash for every Traveler, taxes and fees plus Positioning,
    compares with the Cash Limit, to the nearest $10, e.g. "about $150 over"."""
    if brief.cash_limit is None:
        return None
    cash = _usd(proposal)
    if cash is None:
        taxes = [c.taxes_per_seat for c in proposal.choices]
        if None in taxes:
            return "unknown: taxes not given for every seat"
        for part in proposal.positioning:
            if part.cost is None:
                return f"unknown: {part.no_price} for {part.what}"
        costs = taxes + [part.cost for part in proposal.positioning]
        currencies = sorted({c.currency for c in costs})
        what = "costs" if proposal.positioning else "taxes"
        return f"unknown: {what} are in {' and '.join(currencies)}"
    difference = cash - brief.cash_limit.usd
    rounded = int((abs(difference) / 10).quantize(Decimal(1), ROUND_HALF_UP) * 10)
    if difference > 0:
        return f"about ${rounded:,} over" if rounded else "a few dollars over"
    return f"about ${rounded:,} under" if rounded else "right at the limit"


@dataclass(frozen=True)
class PastAStretch:
    """A flight that would make a Proposal if one cabin's Points Limit bent
    past its Stretch, up to `points_per_seat`."""

    cabin: Cabin
    points_per_seat: int
    proposal: Proposal


def past_a_stretch(
    brief: Brief,
    award_seats: list[AwardSeat],
    transfer_partners: TransferPartnerList,
    today: date,
    refused: Mapping[Cabin, int] = {},
) -> PastAStretch | None:
    """The smallest bend past a Stretch, in one cabin, that would make some
    flight a Proposal; None if none would. Only one cabin bends at a time.
    `refused` holds, per cabin, the fewest points the Planner already said
    no to: bends to that many points or more aren't offered. Ties go to the
    earlier cabin in the Brief, then the better Proposal."""
    found: list[tuple[int, int, PastAStretch]] = []
    for order, (cabin, limit) in enumerate(brief.points_limits.items()):
        allowed = limit.points + limit.stretch
        unlimited = replace(
            brief,
            points_limits={
                **brief.points_limits,
                cabin: PointsLimit(limit.points, stretch=_NO_LIMIT),
            },
        )
        built = build_proposals(unlimited, award_seats, transfer_partners, today)
        for proposal in built.proposals:
            needed = max(
                (c.points_per_seat for c in proposal.choices if c.cabin == cabin),
                default=0,
            )
            if needed <= allowed or needed >= refused.get(cabin, _NO_LIMIT):
                continue
            found.append((needed - allowed, order, PastAStretch(cabin, needed, proposal)))
    if not found:
        return None
    return min(found, key=lambda f: (f[0], f[1]))[2]


_NO_LIMIT = 10**12
