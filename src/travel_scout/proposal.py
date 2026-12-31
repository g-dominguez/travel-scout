"""Proposals: one set of flights, with what each Booking Group would book."""

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum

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


class PartKind(Enum):
    FLIGHT = "flight"
    TRAIN = "train"
    STAY = "stay"


@dataclass(frozen=True)
class PositioningPart:
    """One piece of Positioning: a flight or train to or from the award
    flight, or extra nights waiting for it. Costs cover every Traveler."""

    kind: PartKind
    origin: str  # for a stay, where it is
    destination: str  # for a stay, the same as `origin`
    on: date  # the travel day, or the first night of a stay
    cost: Money | None  # None when no price was found or the lookup failed
    sources: tuple[str, ...] = ()  # links the cost was read from
    nights: int = 0  # stays only
    labels: tuple[str, ...] = ()  # e.g. "separate tickets", "estimate", "award"
    departs_at: str | None = None  # local times, flights only
    arrives_at: str | None = None
    flight_numbers: str | None = None
    choices: tuple["GroupChoice", ...] = ()  # an award flight: what each group books
    lookup_failed: bool = False  # no cost because a price lookup failed

    @property
    def no_price(self) -> str:
        """Why there is no cost: the lookup failed, or it found nothing."""
        return "price lookup failed" if self.lookup_failed else "no price found"

    @property
    def points(self) -> int:
        """Points for every Traveler, when the flight is an award."""
        return sum(c.points_per_seat * c.seats for c in self.choices)

    @property
    def what(self) -> str:
        """E.g. "JFK to LAX flight on Sun 18 Jul 2027" or "2 extra nights near FCO"."""
        day = f"{self.on:%a} {self.on.day} {self.on:%b %Y}"
        if self.kind == PartKind.STAY:
            nights = f"{self.nights} extra night{'s' if self.nights != 1 else ''}"
            return f"{nights} near {self.origin} from {day}"
        return f"{self.origin} to {self.destination} {self.kind.value} on {day}"

    @property
    def text(self) -> str:
        """E.g. "JFK to LAX flight on Sun 18 Jul 2027, separate tickets: $1,200
        (source: https://...)"."""
        labels = "".join(f", {label}" for label in self.labels)
        if self.cost is None:
            cost = self.no_price
        else:
            cost = _money(self.cost)
            if self.points:
                cost = f"{self.points:,} points + {cost}"
        sources = f" (source: {', '.join(self.sources)})" if self.sources else ""
        return f"{self.what}{labels}: {cost}{sources}"


def _money(money: Money) -> str:
    if money.currency == "USD":
        return f"${money.amount:,.0f}"
    return f"{money.amount:,.0f} {money.currency}"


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
    arrives_at: str | None = None  # local time at the destination
    positioning: tuple[PositioningPart, ...] = ()  # in travel order
    airlines: str = ""  # the carriers, as the source gives them; "" if not given

    @property
    def copy_for_the_group(self) -> str:
        """Text the Planner can forward as is: the flights, any Positioning in
        travel order with its cost and source, then for each
        Booking Group its seats, program, points per seat and which card to
        transfer from, then the warning."""
        parts = [self.flight_line]
        if self.positioning:
            parts.append(
                "\n".join(
                    ["Positioning, for all Travelers together:"]
                    + [f"  {part.text}" for part in self.positioning]
                )
            )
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
        """Points for every Traveler's seat combined, award Positioning included."""
        award = sum(c.points_per_seat * c.seats for c in self.choices)
        return award + sum(part.points for part in self.positioning)

    @property
    def cash(self) -> Money | None:
        """Taxes and fees plus Positioning, for every Traveler combined. None
        when some part is unknown or they come in more than one currency."""
        parts = [total_taxes(self.choices), *(p.cost for p in self.positioning)]
        if None in parts or len({p.currency for p in parts}) > 1:
            return None
        return Money(sum(p.amount for p in parts), parts[0].currency)

    @property
    def cash_lines(self) -> tuple[str, ...]:
        """Each part of the cash cost on its own line: taxes and fees, then
        each piece of Positioning in travel order."""
        taxes = total_taxes(self.choices)
        lines = [
            "Award taxes and fees: "
            + (_money(taxes) if taxes else "not given for every seat")
        ]
        lines.extend(part.text for part in self.positioning)
        return tuple(lines)


def total_taxes(choices: Sequence[GroupChoice]) -> Money | None:
    """Taxes and fees for every Traveler on these choices combined. None when
    some are unknown or they come in more than one currency."""
    taxes = [c.taxes_per_seat for c in choices]
    if not taxes or None in taxes or len({t.currency for t in taxes}) > 1:
        return None
    total = sum(t.amount * c.seats for t, c in zip(taxes, choices))
    return Money(total, taxes[0].currency)


# --- What the thread shows --------------------------------------------------


def proposal_id(proposal: Proposal) -> str:
    """A short ID for the Proposal's flight that stays the same across
    rebuilds, so the thread can open it again."""
    p = proposal
    parts = [p.origin, p.destination, p.departs_on.isoformat(), p.flight_numbers or "", p.departs_at or ""]
    if not p.flight_numbers:
        # Without flight numbers, flights on different programs or airlines
        # can't be told apart otherwise (as the builder groups them).
        parts += [*unnumbered_flight(p)]
    if paid := positioning_paid(p):
        parts.append(paid)
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:12]


def positioning_paid(proposal: Proposal) -> str | None:
    """How each Positioning flight is paid, e.g. "NCE to FCO cash, JFK to
    LAX award", which tells apart the versions of a Proposal built for each
    way to pay. None without Positioning flights. A flight with no price
    counts as cash: an award is only used when one was found."""
    flights = [
        f"{part.origin} to {part.destination} {'award' if part.choices else 'cash'}"
        for part in proposal.positioning
        if part.kind == PartKind.FLIGHT
    ]
    return ", ".join(flights) or None


def unnumbered_flight(proposal: Proposal) -> tuple[str, str]:
    """For a flight the source gave no numbers for: its program(s) and
    airlines, which the builder keeps apart."""
    programs = "+".join(sorted({c.program for c in proposal.choices}))
    return programs, proposal.airlines


@dataclass(frozen=True)
class GroupView:
    """What one Booking Group books, as the thread shows it."""

    booking_group: str
    line: str  # e.g. "2 seats: premium economy on aeroplan, 55,000 points per seat"
    details: tuple[str, ...]  # transfers, Mixed Cabin, Last Seen, the "or" line


@dataclass(frozen=True)
class ProposalView:
    """A Proposal with every detail as text, as the thread shows it."""

    proposal_id: str
    flight: str
    arrives: str | None
    labels: tuple[str, ...]
    price: str  # points next to cash, for everyone
    cash_limit_status: str | None
    groups: tuple[GroupView, ...]
    seats: tuple[str, ...]  # seats left against seats needed
    cash_lines: tuple[str, ...]
    booking_links: tuple[tuple[str, str], ...]  # (program, link)
    warning: str
    copy_for_the_group: str


def view_of(proposal: Proposal) -> ProposalView:
    p = proposal
    return ProposalView(
        proposal_id=proposal_id(p),
        flight=p.flight_line,
        arrives=_arrives(p.arrives_at),
        labels=p.labels,
        price=_price(p),
        cash_limit_status=p.cash_limit_status,
        groups=tuple(_group_view(c) for c in p.choices),
        seats=tuple(count.text for count in p.seats),
        cash_lines=p.cash_lines,
        booking_links=p.booking_links,
        warning=p.warning,
        copy_for_the_group=p.copy_for_the_group,
    )


def _arrives(arrives_at: str | None) -> str | None:
    """E.g. "arrives 6 Mar 2027 at 15:20 local", from a local ISO time."""
    if not arrives_at:
        return None
    at = datetime.fromisoformat(arrives_at)
    return f"arrives {at.day} {at:%b %Y} at {at:%H:%M} local"


def _price(proposal: Proposal) -> str:
    """E.g. "85,000 points and $56 cash for everyone"."""
    cash = proposal.cash
    money = f"{_money(cash)} cash" if cash else "cash not known"
    return f"{proposal.points:,} points and {money} for everyone"


def _group_view(choice: GroupChoice) -> GroupView:
    c = choice
    seats = f"{c.seats} seat{'s' if c.seats != 1 else ''}"
    details = []
    if c.transfers:
        details.append(f"Transfer from: {' or '.join(c.transfer_lines)}")
    if c.mixed_cabin_line:
        details.append(c.mixed_cabin_line)
    details.append(c.last_seen_line)
    if c.or_line:
        details.append(c.or_line)
    return GroupView(
        booking_group=c.booking_group,
        line=f"{seats}: {c.cabin.value} on {c.program}, {c.points_per_seat:,} points per seat",
        details=tuple(details),
    )
