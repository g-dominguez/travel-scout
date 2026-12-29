"""The Brief: what Travel Scout looks for, and the limits it works within.

A Brief is one-way only: it has a starting point and a destination, and no
return. See GLOSSARY.md for the terms used here.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from enum import Enum


class Cabin(Enum):
    ECONOMY = "economy"
    PREMIUM_ECONOMY = "premium economy"
    BUSINESS = "business"
    FIRST = "first"


class CardProgram(Enum):
    CHASE = "Chase"
    AMEX = "Amex"
    CAPITAL_ONE = "Capital One"


@dataclass(frozen=True)
class BookingGroup:
    """Travelers who share one award booking and pay with their own points.

    Holds the card programs the group has, never balances.
    """

    travelers: tuple[str, ...]
    card_programs: frozenset[CardProgram]
    acceptable_cabins: tuple[Cabin, ...]  # in order of preference

    @property
    def label(self) -> str:
        """How the Planner sees this group in messages, e.g. "Ana & Ben"."""
        return " & ".join(self.travelers)


@dataclass(frozen=True)
class PointsLimit:
    """Most points per seat for one cabin, plus how far it may bend unasked."""

    points: int
    stretch: int = 0


@dataclass(frozen=True)
class CashLimit:
    """Most cash in USD for all Travelers combined. Soft: going over flags."""

    usd: int
    stretch_usd: int = 0


@dataclass(frozen=True)
class Reach:
    """Airports beyond the starting point or destination the agent may use."""

    description: str
    airports: frozenset[str]


@dataclass(frozen=True)
class Brief:
    owner_id: str
    booking_groups: tuple[BookingGroup, ...]
    origin: str
    leave_no_earlier_than: date
    destination: str
    arrive_by: date
    points_limits: Mapping[Cabin, PointsLimit]
    cash_limit: CashLimit | None
    arrive_by_stretch_days: int = 0
    origin_reach: Reach | None = None
    destination_reach: Reach | None = None
    preferences: tuple[str, ...] = field(default=())  # affect order only

    @property
    def origin_airports(self) -> frozenset[str]:
        """Where the award flight may begin: the starting point plus any Reach."""
        return _with_reach(self.origin, self.origin_reach)

    @property
    def destination_airports(self) -> frozenset[str]:
        """Where the award flight may end: the destination plus any Reach."""
        return _with_reach(self.destination, self.destination_reach)


def _with_reach(airport: str, reach: Reach | None) -> frozenset[str]:
    return frozenset({airport}) | (reach.airports if reach else frozenset())


def validate(brief: Brief) -> list[str]:
    """Return the reasons code can't check this Brief. Empty means valid."""
    reasons = []
    if not brief.owner_id.strip():
        reasons.append("No owner ID")
    if brief.arrive_by < brief.leave_no_earlier_than:
        reasons.append(
            f'"arrive by" ({brief.arrive_by}) is before '
            f'"leave no earlier than" ({brief.leave_no_earlier_than})'
        )
    if not brief.booking_groups:
        reasons.append("No Booking Groups")
    for number, group in enumerate(brief.booking_groups, start=1):
        if not group.travelers:
            reasons.append(f"Booking Group {number} has no Travelers")
        if not group.acceptable_cabins:
            reasons.append(
                f"Booking Group {number} ({group.label}) has no Acceptable Cabins"
            )
        if not group.card_programs:
            reasons.append(
                f"Booking Group {number} ({group.label}) has no card programs"
            )
    group_numbers: dict[str, list[int]] = {}
    for number, group in enumerate(brief.booking_groups, start=1):
        for traveler in group.travelers:
            group_numbers.setdefault(traveler, []).append(number)
    for traveler, numbers in group_numbers.items():
        for number in sorted({n for n in numbers if numbers.count(n) > 1}):
            reasons.append(f"{traveler} is listed twice in Booking Group {number}")
        distinct = sorted(set(numbers))
        if len(distinct) > 1:
            reasons.append(
                f"{traveler} is in more than one Booking Group "
                f"({' and '.join(map(str, distinct))})"
            )
    for cabin in Cabin:
        groups = [g for g in brief.booking_groups if cabin in g.acceptable_cabins]
        if groups and cabin not in brief.points_limits:
            reasons.append(
                f"No Points Limit for {cabin.value}, which these Booking Groups "
                f"accept: {', '.join(g.label for g in groups)}"
            )
    for cabin, limit in brief.points_limits.items():
        if limit.points < 0:
            reasons.append(
                f"Points Limit for {cabin.value} is negative ({limit.points:,})"
            )
        if limit.stretch < 0:
            reasons.append(
                f"Stretch on the Points Limit for {cabin.value} is negative "
                f"({limit.stretch:,})"
            )
    if brief.cash_limit is None:
        reasons.append("No Cash Limit")
    else:
        if brief.cash_limit.usd < 0:
            reasons.append(f"Cash Limit is negative ({_usd(brief.cash_limit.usd)})")
        if brief.cash_limit.stretch_usd < 0:
            reasons.append(
                "Stretch on the Cash Limit is negative "
                f"({_usd(brief.cash_limit.stretch_usd)})"
            )
    if brief.arrive_by_stretch_days < 0:
        reasons.append(
            f'Stretch on "arrive by" is negative ({brief.arrive_by_stretch_days} days)'
        )
    return reasons


def _usd(amount: int) -> str:
    """Whole dollars with the sign first, e.g. -$1,200."""
    return f"-${-amount:,}" if amount < 0 else f"${amount:,}"


class InvalidBrief(Exception):
    """A Brief version was refused approval. `reasons` says why."""

    def __init__(self, reasons: list[str]) -> None:
        super().__init__("; ".join(reasons))
        self.reasons = reasons


class EndReason(Enum):
    BOOKED = "booked"
    STOPPED = "stopped"
    ARRIVE_BY_PASSED = '"arrive by" passed'


class BriefHistory:
    """Every version of one Brief. Only an approved version ever runs, and
    none runs once the Brief has ended."""

    def __init__(self, first_draft: Brief) -> None:
        self._versions = [first_draft]
        self._approved: int | None = None
        self._ended_because: EndReason | None = None

    @classmethod
    def restore(
        cls,
        versions: tuple[Brief, ...],
        approved_version: int | None,
        ended_because: "EndReason | None",
    ) -> "BriefHistory":
        """A history as it was stored. Storage adapters use this; nothing is
        checked again."""
        history = cls(versions[0])
        history._versions = list(versions)
        history._approved = approved_version
        history._ended_because = ended_because
        return history

    @property
    def versions(self) -> tuple[Brief, ...]:
        """Every version, oldest first. Version 1 is `versions[0]`."""
        return tuple(self._versions)

    @property
    def approved_version(self) -> int | None:
        """The version that runs once approved, or None if none is yet."""
        return self._approved

    @property
    def ended_because(self) -> EndReason | None:
        """Why the Brief ended, or None while it hasn't."""
        return self._ended_because

    def end(self, reason: EndReason) -> None:
        """End the Brief for good. Ending one that has already ended keeps the
        first reason."""
        if self._ended_because is None:
            self._ended_because = reason

    def revise(self, changed: Brief) -> int:
        """Add a changed Brief as a new version. It runs only once approved."""
        self._versions.append(changed)
        return len(self._versions)

    def approve(self, version: int) -> None:
        """Approve a version so it runs. Raises InvalidBrief if it can't be checked."""
        if not 1 <= version <= len(self._versions):
            raise ValueError(f"No version {version}")
        reasons = validate(self._versions[version - 1])
        if reasons:
            raise InvalidBrief(reasons)
        self._approved = version

    def runnable(self) -> Brief | None:
        """The most recently approved version, or None if none is approved yet
        or the Brief has ended."""
        if self._approved is None or self._ended_because is not None:
            return None
        return self._versions[self._approved - 1]
