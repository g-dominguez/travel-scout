"""What a Brief has been alerted about so far, and what makes two Proposals the
same flight. Apart from the decider so the grouping can read it too."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from travel_scout.money import Money
from travel_scout.proposal import Proposal, positioning_paid, unnumbered_flight

FlightKey = tuple[str, str, date, str | None, str | None]


def flight_key(proposal: Proposal) -> FlightKey:
    """What makes two Proposals the same flight. Without flight numbers, the
    program and airlines take their place, as the builder keeps such
    flights apart by them. How each Positioning flight is paid is added, so
    the award and cash versions of a Proposal are alerted about apart; it
    goes in the flight's text so histories saved before still load."""
    p = proposal
    flight = p.flight_numbers
    if not flight:
        programs, airlines = unnumbered_flight(p)
        flight = f"no flight numbers: {programs}, airlines {airlines or 'not given'}"
    if paid := positioning_paid(p):
        flight = f"{flight}; Positioning {paid}"
    return (p.origin, p.destination, p.departs_on, flight, p.departs_at)


def old_flight_key(proposal: Proposal) -> FlightKey | None:
    """The key a flight without numbers had before the program and airlines
    were in it, as alert histories stored then hold it."""
    p = proposal
    if p.flight_numbers:
        return None
    return (p.origin, p.destination, p.departs_on, p.flight_numbers, p.departs_at)


@dataclass(frozen=True)
class AlertedFlight:
    """A flight as it stood when it was last alerted."""

    points: int
    cash: Money | None  # taxes and fees for every Traveler; None when unknown
    low_on_seats: bool = False  # as of the last decision, alerted or not
    on_the_list: bool = True  # as of the last decision, alerted or not
    change: str | None = None  # why the last alert email named it, if it did
    # Points per seat by Booking Group when alerted, and before that on a
    # "price dropped". Empty in histories saved before they were kept.
    points_per_seat: Mapping[str, int] = field(default_factory=dict)
    was_points_per_seat: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class CashEmailed:
    """What a Cash Brief's last cash email said, for the next check to
    compare against."""

    on: date  # the UTC day it was sent
    # The cheapest first-choice-cabin fare in USD, for the whole party, then;
    # None when there was none. Set without an email when one first appears.
    cheapest: Decimal | None
    under_limit: bool = False  # a fare at or under the Cash Limit was emailed


@dataclass(frozen=True)
class AlertHistory:
    """What a Brief has been alerted about so far."""

    flights: Mapping[FlightKey, AlertedFlight] = field(default_factory=dict)
    started: datetime | None = None  # the first decision, UTC
    last_summary: datetime | None = None
    alerts_since_summary: int = 0  # Proposals alerted since the last summary
    questions_emailed: frozenset[int] = frozenset()  # Stretch question numbers
    cash: CashEmailed | None = None  # a Cash Brief's, once it has been emailed
