"""The Proposal builder: plain code that turns award seats into ranked,
labeled Proposals for a Brief. No model is involved in these rules."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from travel_scout.brief import BookingGroup, Brief
from travel_scout.ports import AwardSeat
from travel_scout.proposal import (
    CheaperCabin,
    GroupChoice,
    Proposal,
    SeatCount,
    total_taxes,
)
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
    proposals = []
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
        first = flight_seats[0]
        cash = _cash(choices)
        proposals.append(
            Proposal(
                origin=first.origin,
                destination=first.destination,
                departs_on=first.departs_on,
                choices=tuple(choices),
                departs_at=first.departs_at,
                flight_numbers=first.flight_numbers,
                stops=first.stops,
                connections=first.connections,
                labels=_labels(brief, choices, cash),
                cash_limit_status=_cash_limit_status(brief, choices, cash),
                seats=_seat_counts(brief.booking_groups, picked),
            )
        )
    kept = [p for p in proposals if not any(_beats(o, p) for o in proposals)]
    warning = transfer_partners.staleness_warning(today)
    return BuiltProposals(
        proposals=tuple(sorted(kept, key=_order)),
        warnings=(warning,) if warning else (),
    )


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


def _cash(choices: list[GroupChoice]) -> Decimal | None:
    """Taxes and fees for every Traveler in USD, or None if that can't be told."""
    cash = total_taxes(choices)
    return cash.amount if cash and cash.currency == "USD" else None


def _labels(
    brief: Brief, choices: list[GroupChoice], cash: Decimal | None
) -> tuple[str, ...]:
    labels = []
    if any(c.points_per_seat > brief.points_limits[c.cabin].points for c in choices):
        labels.append("stretched")
    if brief.cash_limit and cash is not None and cash > brief.cash_limit.usd:
        labels.append("over Cash Limit")
    return tuple(labels)


def _cash_limit_status(
    brief: Brief, choices: list[GroupChoice], cash: Decimal | None
) -> str | None:
    """How the taxes and fees for every Traveler compare with the Cash Limit,
    to the nearest $10, e.g. "about $150 over"."""
    if brief.cash_limit is None:
        return None
    if cash is None:
        taxes = [c.taxes_per_seat for c in choices]
        if None in taxes:
            return "unknown: taxes not given for every seat"
        currencies = sorted({t.currency for t in taxes})
        return f"unknown: taxes are in {' and '.join(currencies)}"
    difference = cash - brief.cash_limit.usd
    rounded = int((abs(difference) / 10).quantize(Decimal(1), ROUND_HALF_UP) * 10)
    if difference > 0:
        return f"about ${rounded:,} over" if rounded else "a few dollars over"
    return f"about ${rounded:,} under" if rounded else "right at the limit"
