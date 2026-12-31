"""What a whole trip costs: card points per card, the best-card total,
whole-trip cash, extra nights and prices last seen long ago."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from travel_scout.brief import CardProgram
from travel_scout.proposal import (
    GroupChoice,
    PartKind,
    PositioningPart,
    Proposal,
    total_taxes,
)

OLD_AFTER = timedelta(days=3)


@dataclass(frozen=True)
class OldPrice:
    """An award price last seen more than 3 days before the Planner looks."""

    booking_group: str
    program: str
    last_seen: datetime
    leg: str | None  # the Positioning leg, e.g. "JFK to LAX flight on ..."; None for the award flight


@dataclass(frozen=True)
class CardCost:
    card: CardProgram
    points: int  # card points to transfer, rounded up to whole points


@dataclass(frozen=True)
class CardPoints:
    """What one Booking Group's award on one program costs from each of its
    cards that transfer there, for all its seats."""

    booking_group: str
    program: str
    cards: tuple[CardCost, ...]  # cheapest first; () when no card reaches the program


@dataclass(frozen=True)
class TripCost:
    card_points: tuple[CardPoints, ...]
    best_card_points: int | None  # None when some award no card reaches
    cash_usd: Decimal | None  # taxes plus flights and trains, stays left out
    cash_unknown: str | None  # why cash_usd is None
    nights: int  # extra nights away for Positioning, from its stays
    old_prices: tuple[OldPrice, ...]  # award flight first, then legs in travel order


def trip_cost(proposal: Proposal, now: datetime) -> TripCost:
    awards = proposal.choices + tuple(
        c for part in proposal.positioning for c in part.choices
    )
    parts = tuple(_card_points(c) for c in awards)
    unreached = any(not p.cards for p in parts)
    unknown = _why_cash_unknown(proposal)
    return TripCost(
        card_points=parts,
        best_card_points=None if unreached else sum(p.cards[0].points for p in parts),
        cash_usd=None if unknown else _cash(proposal),
        cash_unknown=unknown,
        nights=sum(p.nights for p in proposal.positioning if p.kind == PartKind.STAY),
        old_prices=_old_prices(proposal, now),
    )


def _old_prices(proposal: Proposal, now: datetime) -> tuple[OldPrice, ...]:
    """A price with no Last Seen has an unknown age and isn't called old."""
    awards = [(c, None) for c in proposal.choices] + [
        (c, part.what) for part in proposal.positioning for c in part.choices
    ]
    return tuple(
        OldPrice(c.booking_group, c.program, c.last_seen, leg)
        for c, leg in awards
        if c.last_seen is not None and now - c.last_seen > OLD_AFTER
    )


def _rides(proposal: Proposal) -> list[PositioningPart]:
    return [p for p in proposal.positioning if p.kind != PartKind.STAY]


def _why_cash_unknown(proposal: Proposal) -> str | None:
    if any(c.taxes_per_seat is None for c in proposal.choices):
        return "taxes not given for every seat"
    currencies = sorted({c.taxes_per_seat.currency for c in proposal.choices} - {"USD"})
    if currencies:
        return f"taxes are in {' and '.join(currencies)}"
    for part in _rides(proposal):
        if part.cost is None:
            return f"{part.no_price} for {part.what}"
        if part.cost.currency != "USD":
            return f"{part.what} is in {part.cost.currency}"
    return None


def _cash(proposal: Proposal) -> Decimal:
    """Award taxes for every seat plus every flight and train, in USD.
    Stays are left out."""
    costs = [total_taxes(proposal.choices)] + [p.cost for p in _rides(proposal)]
    return sum(c.amount for c in costs)


def _card_points(choice: GroupChoice) -> CardPoints:
    points = choice.points_per_seat * choice.seats
    cards = [
        CardCost(t.card_program, -(-points * t.card_points // t.program_points))
        for t in choice.transfers
    ]
    return CardPoints(
        choice.booking_group,
        choice.program,
        tuple(sorted(cards, key=lambda card: card.points)),
    )
