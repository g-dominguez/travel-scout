"""Proposals: one set of flights, with what each Booking Group would book."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime

from travel_scout.brief import Cabin
from travel_scout.money import Money
from travel_scout.transfer_partners import TransferPartner

CONFIRM_BEFORE_TRANSFERRING = (
    "Confirm the seats with the airline before transferring any points. "
    "Transfers can't be undone, and the seats shown may be gone."
)


@dataclass(frozen=True)
class CheaperCabin:
    """A cheaper Acceptable Cabin a Booking Group could book on the same flights."""

    cabin: Cabin
    program: str
    points_per_seat: int


@dataclass(frozen=True)
class GroupChoice:
    """What one Booking Group books on a Proposal's flights."""

    booking_group: str  # the group's label, e.g. "Ana & Ben"
    cabin: Cabin
    program: str
    points_per_seat: int
    taxes_per_seat: Money | None  # None when the source doesn't say
    seats: int = 1  # how many Travelers in the group, one seat each
    cheaper: CheaperCabin | None = None
    transfers: tuple[TransferPartner, ...] = ()  # the group's cards that reach `program`
    mixed_cabin_pct: int | None = None  # share of the distance flown below `cabin`
    last_seen: datetime | None = None  # when the source last saw the seats, UTC
    booking_link: str | None = None

    @property
    def mixed_cabin_line(self) -> str | None:
        """E.g. "Mixed Cabin: 20% of the distance is below premium economy"."""
        if not self.mixed_cabin_pct:
            return None
        return (
            f"Mixed Cabin: {self.mixed_cabin_pct}% of the distance is below "
            f"{self.cabin.value}"
        )

    @property
    def last_seen_line(self) -> str:
        """E.g. "Last Seen 31 Jan 2027 14:05 UTC"."""
        if self.last_seen is None:
            return "Last Seen not given"
        seen = self.last_seen
        return f"Last Seen {seen.day} {seen:%b %Y %H:%M} UTC"

    @property
    def transfer_lines(self) -> tuple[str, ...]:
        """E.g. ("Amex to aeroplan, 1:1",)."""
        return tuple(t.text for t in self.transfers)

    @property
    def or_line(self) -> str | None:
        """E.g. "or economy on aeroplan, 30,000 points per seat"."""
        if self.cheaper is None:
            return None
        c = self.cheaper
        return f"or {c.cabin.value} on {c.program}, {c.points_per_seat:,} points per seat"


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
    connections: tuple[str, ...] = ()  # airports where the flight stops, in order
    labels: tuple[str, ...] = ()  # e.g. "stretched", "over Cash Limit"
    cash_limit_status: str | None = None  # e.g. "about $150 over"
    seats: tuple[SeatCount, ...] = ()  # one per cabin and program booked

    @property
    def copy_for_the_group(self) -> str:
        """Text the Planner can forward as is: the flights, then for each
        Booking Group its seats, program, points per seat and which card to
        transfer from, then the warning."""
        parts = [self.flight_line]
        for c in self.choices:
            seats = f"{c.seats} seat{'s' if c.seats != 1 else ''}"
            lines = [
                f"{c.booking_group} ({seats}): {c.cabin.value} on {c.program}, "
                f"{c.points_per_seat:,} points per seat"
            ]
            if c.transfers:
                lines.append(f"  Transfer from: {' or '.join(c.transfer_lines)}")
            if c.booking_link:
                lines.append(f"  Book: {c.booking_link}")
            if c.mixed_cabin_line:
                lines.append(f"  {c.mixed_cabin_line}")
            if c.or_line:
                lines.append(f"  {c.or_line}")
            parts.append("\n".join(lines))
        parts.append(self.warning)
        return "\n\n".join(parts)

    @property
    def warning(self) -> str:
        """The same on every Proposal."""
        return CONFIRM_BEFORE_TRANSFERRING

    @property
    def flight_line(self) -> str:
        """E.g. "XX100: NCE to LAX, leaves Sun 18 Jul 2027 at 10:00 local, nonstop"."""
        flights = self.flight_numbers or "Flight numbers not given"
        day = self.departs_on
        leaves = f"leaves {day:%a} {day.day} {day:%b %Y}"
        if self.departs_at:
            leaves += f" at {self.departs_at[11:16]} local"
        else:
            leaves += ", time not given"
        if self.stops == 0:
            stops = "nonstop"
        else:
            stops = f"{self.stops} stop{'s' if self.stops > 1 else ''}"
            if self.connections:
                stops += f" ({', '.join(self.connections)})"
        return f"{flights}: {self.origin} to {self.destination}, {leaves}, {stops}"

    @property
    def booking_links(self) -> tuple[tuple[str, str], ...]:
        """(program, link) once per program booked, in Booking Group order.
        Programs the source gave no link for are left out."""
        links: dict[str, str] = {}
        for c in self.choices:
            if c.booking_link and c.program not in links:
                links[c.program] = c.booking_link
        return tuple(links.items())

    @property
    def points(self) -> int:
        """Points for every Traveler's seat combined."""
        return sum(c.points_per_seat * c.seats for c in self.choices)

    @property
    def cash(self) -> Money | None:
        """Taxes and fees for every Traveler combined. None when some are
        unknown or they come in more than one currency."""
        return total_taxes(self.choices)


def total_taxes(choices: Sequence[GroupChoice]) -> Money | None:
    """Taxes and fees for every Traveler on these choices combined. None when
    some are unknown or they come in more than one currency."""
    taxes = [c.taxes_per_seat for c in choices]
    if not taxes or None in taxes or len({t.currency for t in taxes}) > 1:
        return None
    total = sum(t.amount * c.seats for t, c in zip(taxes, choices))
    return Money(total, taxes[0].currency)
