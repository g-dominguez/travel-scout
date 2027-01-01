"""The Brief: what Travel Scout looks for, and the limits it works within.

A Brief is one-way only: it has a starting point and a destination, and no
return. There are two kinds: an award Brief (`Brief`), searched on seats.aero
and paid with points, and a Cash Brief (`CashBrief`), whose cash fares are
searched on Google Flights. See GLOSSARY.md for the terms used here.
"""

import re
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


@dataclass(frozen=True)
class Party:
    """How many Travelers of each kind a cash fare is for. Google allows 9 in
    all, at most one infant on a lap per adult and two infants per adult."""

    adults: int
    children: int = 0
    infants_in_seat: int = 0
    infants_on_lap: int = 0

    @property
    def total(self) -> int:
        return self.adults + self.children + self.infants_in_seat + self.infants_on_lap


@dataclass(frozen=True)
class CashPlace:
    """One end of a Cash Brief: an airport, a short list of airports, or a
    Google city code (one search covers all the city's airports). With a city
    code, `name` is Google's name for the city and `city_airports` the airports
    Google listed for it, shown to the Planner but not searched one by one."""

    airports: tuple[str, ...] = ()
    city_code: str | None = None
    name: str = ""
    city_airports: tuple[str, ...] = ()

    @property
    def search_ids(self) -> tuple[str, ...]:
        """What each search names for this end: the city code, or each airport."""
        return (self.city_code,) if self.city_code else self.airports

    @property
    def label(self) -> str:
        """How the Planner sees it, e.g. "London, United Kingdom" or "LHR or LGW"."""
        if self.city_code:
            return self.name or self.city_code
        return " or ".join(self.airports)


@dataclass(frozen=True)
class CashBrief:
    """A Brief for cash fares. All Travelers fly on the same flights, in one
    of the same Acceptable Cabins. The Cash Limit only flags fares over it."""

    owner_id: str
    origin: CashPlace
    destination: CashPlace
    leave_no_earlier_than: date
    arrive_by: date
    party: Party
    acceptable_cabins: tuple[Cabin, ...]  # in order of preference
    cash_limit_usd: int | None
    arrive_by_stretch_days: int = 0
    max_stops: int | None = None
    airlines: tuple[str, ...] = ()  # IATA airline codes or alliances to keep
    avoid_connections: tuple[str, ...] = ()  # connecting airports to avoid
    preferences: tuple[str, ...] = field(default=())  # affect order only
    every_other_day: bool = False  # search each departure date every other day


AnyBrief = Brief | CashBrief


def _with_reach(airport: str, reach: Reach | None) -> frozenset[str]:
    return frozenset({airport}) | (reach.airports if reach else frozenset())


def validate(brief: AnyBrief) -> list[str]:
    """Return the reasons code can't check this Brief. Empty means valid."""
    if isinstance(brief, CashBrief):
        return _validate_cash(brief)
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


MOST_TRAVELERS = 9
"""Google Flights prices at most 9 Travelers in one search."""


ALLIANCES = ("ONEWORLD", "SKYTEAM", "STAR_ALLIANCE")
"""The alliances a Cash Brief may keep, as Google Flights names them."""


def _validate_cash(brief: CashBrief) -> list[str]:
    reasons = []
    if not brief.owner_id.strip():
        reasons.append("No owner ID")
    reasons += _place_reasons(brief.origin, "starting point")
    reasons += _place_reasons(brief.destination, "destination")
    if brief.origin.search_ids and set(brief.origin.search_ids) == set(
        brief.destination.search_ids
    ):
        reasons.append("The starting point and the destination are the same")
    if brief.arrive_by < brief.leave_no_earlier_than:
        reasons.append(
            f'"arrive by" ({brief.arrive_by}) is before '
            f'"leave no earlier than" ({brief.leave_no_earlier_than})'
        )
    if brief.arrive_by_stretch_days < 0:
        reasons.append(
            f'Stretch on "arrive by" is negative ({brief.arrive_by_stretch_days} days)'
        )
    reasons += _party_reasons(brief.party)
    if not brief.acceptable_cabins:
        reasons.append("No Acceptable Cabins")
    for cabin in dict.fromkeys(brief.acceptable_cabins):
        if brief.acceptable_cabins.count(cabin) > 1:
            reasons.append(f"{cabin.value} is listed twice in Acceptable Cabins")
    if brief.cash_limit_usd is not None and brief.cash_limit_usd < 0:
        reasons.append(f"Cash Limit is negative ({_usd(brief.cash_limit_usd)})")
    if brief.max_stops is not None and brief.max_stops < 0:
        reasons.append(f"Max stops is negative ({brief.max_stops})")
    for airline in brief.airlines:
        if not (re.fullmatch(r"[A-Z0-9]{2}", airline) or airline in ALLIANCES):
            reasons.append(
                f'"{airline}" isn\'t an airline code or alliance '
                "(ONEWORLD, SKYTEAM or STAR_ALLIANCE)"
            )
    for airport in brief.avoid_connections:
        if not _is_airport(airport):
            reasons.append(
                f'"{airport}" isn\'t an airport code (connecting airports to avoid)'
            )
    return reasons


def _is_airport(code: str) -> bool:
    return bool(re.fullmatch(r"[A-Z]{3}", code))


def _place_reasons(place: CashPlace, end: str) -> list[str]:
    if place.city_code and place.airports:
        return [f"The {end} is both a city and airports; pick one"]
    if place.city_code:
        if not re.fullmatch(r"/[mg]/[0-9a-z_]+", place.city_code):
            return [f'"{place.city_code}" isn\'t a Google city code ({end})']
        return []
    if not place.airports:
        return [f"No {end}"]
    return [
        f'"{airport}" isn\'t an airport code ({end})'
        for airport in place.airports
        if not _is_airport(airport)
    ]


def _party_reasons(party: Party) -> list[str]:
    reasons = []
    for label, count in (
        ("Adults", party.adults),
        ("Children", party.children),
        ("Infants in a seat", party.infants_in_seat),
        ("Infants on a lap", party.infants_on_lap),
    ):
        if count < 0:
            reasons.append(f"{label} can't be negative ({count})")
    if reasons:
        return reasons
    if party.adults == 0:
        reasons.append("No adults (at least one must fly)")
    if party.total > MOST_TRAVELERS:
        reasons.append(
            f"{party.total} Travelers is more than Google allows "
            f"({MOST_TRAVELERS} at most)"
        )
    adults = f"{party.adults} adult{'s' if party.adults != 1 else ''}"
    if party.adults and party.infants_on_lap > party.adults:
        reasons.append(
            f"{party.infants_on_lap} infants on a lap for {adults} "
            "(at most one per adult)"
        )
    infants = party.infants_on_lap + party.infants_in_seat
    if party.adults and infants > 2 * party.adults:
        reasons.append(f"{infants} infants for {adults} (at most two per adult)")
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
    """Why a Brief ended for good. Pausing isn't an end (#87)."""

    BOOKED = "booked"
    ARRIVE_BY_PASSED = '"arrive by" passed'


class BriefHistory:
    """Every version of one Brief. Only an approved version ever runs, and
    none runs while the Brief is paused or once it has ended."""

    def __init__(self, first_draft: Brief) -> None:
        self._versions = [first_draft]
        self._approved: int | None = None
        self._ended_because: EndReason | None = None
        self._paused = False

    @classmethod
    def restore(
        cls,
        versions: tuple[Brief, ...],
        approved_version: int | None,
        ended_because: "EndReason | None",
        paused: bool = False,
    ) -> "BriefHistory":
        """A history as it was stored. Storage adapters use this; nothing is
        checked again."""
        history = cls(versions[0])
        history._versions = list(versions)
        history._approved = approved_version
        history._ended_because = ended_because
        history._paused = paused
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

    @property
    def paused(self) -> bool:
        """Whether the Planner paused the Brief. A paused Brief doesn't run
        until resumed, but it hasn't ended."""
        return self._paused

    def end(self, reason: EndReason) -> None:
        """End the Brief for good, paused or not. Ending one that has already
        ended keeps the first reason."""
        if self._ended_because is None:
            self._ended_because = reason
            self._paused = False

    def pause(self) -> None:
        """Turn the Brief off until it is resumed. An ended Brief stays ended."""
        if self._ended_because is None:
            self._paused = True

    def resume(self) -> None:
        """Turn a paused Brief back on."""
        self._paused = False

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
        """The most recently approved version, or None if none is approved
        yet, the Brief is paused or it has ended."""
        if self._approved is None or self._ended_because is not None or self._paused:
            return None
        return self._versions[self._approved - 1]
