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
    seats: int = 1  # how many Travelers in the group, one seat each


@dataclass(frozen=True)
class SeatCount:
    """Seats left in one cabin and program against the seats the Booking
    Groups booking it need."""

    cabin: Cabin
    program: str
    left: int | None  # None when the source doesn't say
    needed: int

    @property
    def tight(self) -> bool:
        """At most one seat to spare."""
        return self.left is not None and self.left - self.needed <= 1

    @property
    def text(self) -> str:
        """E.g. "premium economy, aeroplan: 7 left, need 6, tight"."""
        where = f"{self.cabin.value}, {self.program}"
        if self.left is None:
            return f"{where}: need {self.needed}, seats left unknown"
        tight = ", tight" if self.tight else ""
        return f"{where}: {self.left} left, need {self.needed}{tight}"


@dataclass(frozen=True)
class Proposal:
    origin: str
    destination: str
    departs_on: date
    choices: tuple[GroupChoice, ...]  # one per Booking Group
    departs_at: str | None = None  # local time at the origin
    flight_numbers: str | None = None
    stops: int = 0
    labels: tuple[str, ...] = ()  # e.g. "stretched"
    seats: tuple[SeatCount, ...] = ()  # one per cabin and program booked

    @property
    def points(self) -> int:
        """Points for every Traveler's seat combined."""
        return sum(c.points_per_seat * c.seats for c in self.choices)

    @property
    def cash(self) -> Money | None:
        """Taxes and fees for every Traveler combined. None when some are
        unknown or they come in more than one currency."""
        taxes = [c.taxes_per_seat for c in self.choices]
        if not taxes or None in taxes or len({t.currency for t in taxes}) > 1:
            return None
        total = sum(t.amount * c.seats for t, c in zip(taxes, self.choices))
        return Money(total, taxes[0].currency)
