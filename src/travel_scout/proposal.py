"""Proposals: one set of flights, with what each Booking Group would book."""

from dataclasses import dataclass
from datetime import date

from travel_scout.brief import Cabin
from travel_scout.money import Money


@dataclass(frozen=True)
class GroupChoice:
    """What one Booking Group books on a Proposal's flights."""

    booking_group: str  # the group's label, e.g. "Ana & Ben"
    cabin: Cabin
    program: str
    points_per_seat: int
    taxes_per_seat: Money | None  # None when the source doesn't say


@dataclass(frozen=True)
class Proposal:
    origin: str
    destination: str
    departs_on: date
    choices: tuple[GroupChoice, ...]  # one per Booking Group
