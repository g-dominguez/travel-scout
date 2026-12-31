"""The ports the Engine depends on. Each has a real adapter (added later) and an
in-memory fake in `travel_scout.fakes`.

These interfaces are the thinnest that the Engine tracer needs. They grow as
later stages use them.
"""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import TYPE_CHECKING, Protocol

from travel_scout.brief import Brief, BriefHistory, Cabin, Party
from travel_scout.money import Money
from travel_scout.proposal import Proposal
from travel_scout.transfer_partners import TransferPartnerList

if TYPE_CHECKING:
    from travel_scout.alerts import AlertHistory
    from travel_scout.chat import StretchQuestion, Thread


# --- Award source -----------------------------------------------------------


@dataclass(frozen=True)
class AwardSearch:
    """One award search, one call to the award source: every route from any
    of `origins` to any of `destinations`, over a range of departure dates,
    in any of the given cabins.

    `origins` and `destinations` take one airport code or several; they are
    kept as sets of codes, so the same airports in any order are the same
    search."""

    origins: frozenset[str]
    destinations: frozenset[str]
    first_date: date
    last_date: date
    cabins: frozenset[Cabin]
    # Loyalty Programs to search, as the award source names them. Empty means
    # every program.
    programs: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        for name in ("origins", "destinations"):
            codes = getattr(self, name)
            if isinstance(codes, str):
                codes = (codes,)
            codes = frozenset(code.strip().upper() for code in codes)
            if not codes:
                raise ValueError(f"An award search needs {name}.")
            object.__setattr__(self, name, codes)

    @property
    def route(self) -> str:
        """E.g. "NCE to LAX", or "CDG/NCE to JFK/LAX" for several airports."""
        return f"{'/'.join(sorted(self.origins))} to {'/'.join(sorted(self.destinations))}"

    def covers(self, origin: str, destination: str) -> bool:
        """Whether a flight from `origin` to `destination` is on its routes."""
        return origin in self.origins and destination in self.destinations


@dataclass(frozen=True)
class AwardSeat:
    """Award availability on one flight, in one cabin, through one Loyalty Program."""

    program: str
    origin: str
    destination: str
    departs_on: date
    cabin: Cabin
    points_per_seat: int
    taxes_per_seat: Money | None  # None when the source doesn't say
    seats_left: int | None  # None when the source doesn't say
    departs_at: str | None = None  # local time at the origin, e.g. "2027-03-03T11:05:00"
    arrives_at: str | None = None  # local time at the destination
    airlines: str = ""
    flight_numbers: str | None = None
    stops: int = 0
    connections: tuple[str, ...] = ()  # airports where the flight stops, in order
    mixed_cabin_pct: int | None = None  # share of the distance flown below `cabin`
    last_seen: datetime | None = None  # when the source last saw these seats, UTC
    booking_link: str | None = None


class AwardSourceError(Exception):
    """The award source couldn't answer. Never means "no seats"."""


class AwardSource(Protocol):
    def search(self, search: AwardSearch) -> list[AwardSeat]:
        """Award seats matching the search; an empty list means none were found.
        Raises AwardSourceError if the call failed."""
        ...


# --- Positioning price source (ADR 0004) ------------------------------------


@dataclass(frozen=True)
class Price:
    usd: Decimal
    source_url: str
    is_estimate: bool = False
    other_sources: tuple[str, ...] = ()  # more links the price was read from

    @property
    def sources(self) -> tuple[str, ...]:
        return (self.source_url, *self.other_sources)


@dataclass(frozen=True)
class Fare:
    """A cash fare for one flight, for every Traveler together."""

    price: Price
    departs_at: str | None  # local time at the origin, e.g. "2027-07-18T19:30:00"
    arrives_at: str | None  # local time at the destination
    flight_numbers: str | None = None


class PositioningPriceError(Exception):
    """The price source couldn't answer. Never means "no price found"."""


class PositioningPrices(Protocol):
    """Cash prices for Positioning (ADR 0004). Each method raises
    PositioningPriceError if the call failed."""

    def flight_fares(
        self, origin: str, destination: str, on: date, travelers: int
    ) -> list[Fare]:
        """Cash fares for every Traveler on one day; empty if none were found."""
        ...

    def stay(
        self, airport: str, check_in: date, nights: int, travelers: int
    ) -> Price | None:
        """The cash price of rooms for every Traveler near an airport for the
        nights, or None if none was found."""
        ...

    def train_estimate(self, origin: str, destination: str) -> Price | None:
        """An estimated train fare for one seat between two places, read from
        web search and marked as an estimate, or None if none was found."""
        ...


# --- Cash fare source (Cash Briefs, #51) --------------------------------------


@dataclass(frozen=True)
class CashSegment:
    airline: str  # IATA code of the airline selling it
    flight_number: str
    origin: str
    destination: str
    departs_at: str | None  # local time, e.g. "2027-05-04T09:00:00"
    arrives_at: str | None
    cabin: str | None  # "economy", "premium_economy", "business" or "first"


@dataclass(frozen=True)
class CashFlight:
    """One itinerary from a cash search, priced for the whole Party."""

    price: Decimal
    currency: str  # as Google gave it; not always the currency asked for
    stops: int
    duration_minutes: int | None
    segments: tuple[CashSegment, ...]
    cabin_matches: bool  # False: Google listed its cheapest other cabin


@dataclass(frozen=True)
class CashFareResult:
    flights: tuple[CashFlight, ...]
    price_level: str | None  # Google's "low", "typical" or "high"; None if not given
    lowest_price: Decimal | None  # Google's current lowest fare, in USD
    search_url: str  # the Google Flights search, for the Planner to open
    credits: int  # what the search cost in Firecrawl credits


class CashFareError(Exception):
    """A cash search failed. Never means "no fares found". `kind` says why,
    so the searcher can tell a block or a burst from a lasting failure."""

    RATE_LIMITED = "rate_limited"  # HTTP 429
    BLOCKED = "blocked"  # Google blocked Firecrawl (`upstream_blocked`)
    OUT_OF_CREDITS = "out_of_credits"  # HTTP 402
    OTHER = "other"

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


class CashFares(Protocol):
    def search(
        self,
        origin: str,
        destination: str,
        on: date,
        cabin: str,
        party: Party,
        *,
        max_stops: int | None = None,
        airlines: tuple[str, ...] = (),
        avoid_connections: tuple[str, ...] = (),
    ) -> CashFareResult:
        """One-way cash fares on one day. `origin` and `destination` are an
        airport code or a Google city id. `airlines` holds IATA codes or
        alliances (ONEWORLD, SKYTEAM, STAR_ALLIANCE). Raises CashFareError if
        the search failed."""
        ...


@dataclass(frozen=True)
class CashSearch:
    """One cash search a Cash Brief makes: one route, one departure date, one
    Acceptable Cabin. `origin` and `destination` are an airport code or a
    Google city code, as the Brief names its ends."""

    origin: str
    destination: str
    on: date
    cabin: Cabin


@dataclass(frozen=True)
class CashSearchRecord:
    """One try of a cash search for one Brief. `failure` is the
    CashFareError kind, or None when the search got an answer (fares found
    or not)."""

    brief_id: str
    search: CashSearch
    at: datetime  # when the search was made, UTC
    failure: str | None = None


@dataclass(frozen=True)
class CashResult:
    """What one good cash search returned, as the source gave it."""

    search: CashSearch
    seen_at: datetime  # UTC
    result: CashFareResult


@dataclass(frozen=True)
class PlaceSuggestion:
    """A place Google Flights suggests for a name: a city (its `id` is a Google
    city code such as "/m/0abc1") or an airport (its `id` is the IATA code)."""

    id: str
    kind: str  # "city" or "airport"
    name: str  # e.g. "London, United Kingdom" or "Heathrow Airport"
    city: str  # the city it is in or is


class PlaceLookupError(Exception):
    """A place lookup failed. Never means "no such place"."""


class PlaceFinder(Protocol):
    def suggest(self, query: str) -> list[PlaceSuggestion]:
        """Google Flights' cities and airports for a name, in Google's order.
        Raises PlaceLookupError if the lookup failed."""
        ...


# --- Model ------------------------------------------------------------------


class ModelError(Exception):
    """The model couldn't answer, for example because Bedrock refused the call."""


class Model(Protocol):
    def respond(self, prompt: str) -> str:
        """The model's reply to one prompt. Raises ModelError if the call failed."""
        ...


# --- Mailer -----------------------------------------------------------------


@dataclass(frozen=True)
class Email:
    """One plain-text email to the Planner."""

    to: str
    subject: str
    body: str


class Mailer(Protocol):
    def send(self, email: Email) -> None: ...


# --- Clock ------------------------------------------------------------------


class Clock(Protocol):
    def now(self) -> datetime:
        """The current time, timezone-aware, in UTC."""
        ...


# --- Spend meter ------------------------------------------------------------


class SpendMeterError(Exception):
    """This month's spend couldn't be read."""


class SpendMeter(Protocol):
    def spent_this_month_usd(self) -> Decimal:
        """What Bedrock, AWS and Firecrawl have cost so far this month.
        Raises SpendMeterError if it can't be read."""
        ...


# --- Schedules --------------------------------------------------------------


class SchedulesError(Exception):
    """The busy jobs couldn't be turned on or off."""


class Schedules(Protocol):
    """The busy scheduled jobs: running searches, building Proposals and
    sending alerts. The daily search picks job is not one of them and is
    never turned off. Both calls are safe to repeat."""

    def turn_on(self) -> None:
        """Raises SchedulesError if it couldn't."""
        ...

    def turn_off(self) -> None:
        """Raises SchedulesError if it couldn't."""
        ...


# --- Search record ----------------------------------------------------------


class Outcome(Enum):
    SEATS = "seats"
    NO_SEATS = "no seats"
    FAILED = "failed"  # the call failed; says nothing about availability


@dataclass(frozen=True)
class SearchRecord:
    """One call to the award source, made for one Brief, and what came back."""

    brief_id: str
    search: AwardSearch
    at: datetime  # when the call was made, UTC
    outcome: Outcome
    seats_found: int = 0
    for_positioning: bool = False  # a connecting leg's award lookup


# --- Found seats ------------------------------------------------------------


@dataclass(frozen=True)
class FoundSeats:
    """The seats one search last found for a Brief. A Brief's current seats
    are what each of its distinct searches last found, together."""

    search: AwardSearch
    at: datetime  # when the call was made, UTC
    seats: tuple[AwardSeat, ...]


# --- Search picks -----------------------------------------------------------


@dataclass(frozen=True)
class SearchPicks:
    """The searches picked for one Brief on one UTC day, after code checked
    the model's picks. `rejected` says why each refused pick was refused.

    `brief` is the approved version they were picked for and `programs` the
    Loyalty Programs its cards reached then. Picks drive searches only while
    both still match: a newly approved version, or a changed Transfer
    Partner list, gets new picks. Picks saved before these were kept have
    None and are picked again."""

    day: date
    searches: tuple[AwardSearch, ...]
    rejected: tuple[str, ...] = ()
    brief: Brief | None = None
    programs: frozenset[str] | None = None


# --- Storage ----------------------------------------------------------------


class Storage(Protocol):
    def add_brief(self, history: BriefHistory) -> str:
        """Store a new Brief's history and return its ID."""
        ...

    def brief(self, brief_id: str) -> BriefHistory: ...

    def save_brief(self, brief_id: str, history: BriefHistory) -> None: ...

    def brief_ids(self) -> list[str]: ...

    def save_found_seats(self, brief_id: str, found: FoundSeats) -> None:
        """Replace what `found.search` last found for a Brief. Other searches'
        seats are kept."""
        ...

    def drop_found_seats(self, brief_id: str, search: AwardSearch) -> None:
        """Forget what one search found for a Brief, if anything."""
        ...

    def found_seats(self, brief_id: str) -> list[FoundSeats]:
        """What each of the Brief's searches last found, one entry per search."""
        ...

    def save_proposals(self, brief_id: str, proposals: list[Proposal]) -> None: ...

    def proposals(self, brief_id: str) -> list[Proposal]: ...

    def save_transfer_partners(self, partners: TransferPartnerList) -> None:
        """Replace the Planner's Transfer Partner list."""
        ...

    def transfer_partners(self) -> TransferPartnerList | None:
        """The Planner's Transfer Partner list, or None if none is kept yet."""
        ...

    def record_search(self, record: SearchRecord) -> None:
        """Add one search to the record. Records are never changed; storage
        may drop one 30 days after its search."""
        ...

    def search_records(self, since: datetime) -> list[SearchRecord]:
        """The searches made at or after `since`, oldest first. Read only as
        far back as needed: the record grows by hundreds of searches a day."""
        ...

    def save_build_inputs(self, brief_id: str, inputs: object) -> None:
        """What a Brief's Proposals were last built from."""
        ...

    def build_inputs(self, brief_id: str) -> object | None: ...

    def save_builds_short(self, brief_id: str, count: int) -> None:
        """How many of a Brief's builds in a row, up to the latest, didn't
        finish Positioning. 0 once one does."""
        ...

    def builds_short(self, brief_id: str) -> int: ...

    def save_positioning_price(
        self, key: tuple, value: object, saved_at: datetime
    ) -> None:
        """Save a Positioning price lookup, found or not, for reuse."""
        ...

    def positioning_price(self, key: tuple) -> tuple[object, datetime] | None:
        """A saved lookup and when it was saved, or None if there is none."""
        ...

    def save_search_picks(self, brief_id: str, picks: SearchPicks) -> None:
        """Replace the Brief's latest search picks."""
        ...

    def search_picks(self, brief_id: str) -> SearchPicks | None:
        """The Brief's latest search picks, or None if none were made yet."""
        ...

    def save_alert_history(self, brief_id: str, history: "AlertHistory") -> None:
        """Replace what the Brief has been alerted about."""
        ...

    def alert_history(self, brief_id: str) -> "AlertHistory":
        """What the Brief has been alerted about; empty if nothing yet."""
        ...

    def add_thread(self, thread: "Thread") -> str:
        """Store a new chat thread and return its ID. Its Brief, once it has
        one, is stored under the same ID with `save_brief`."""
        ...

    def thread(self, thread_id: str) -> "Thread":
        """A stored thread. Raises KeyError if there is none."""
        ...

    def save_thread(self, thread_id: str, thread: "Thread") -> None: ...

    def thread_ids(self) -> list[str]:
        """Every thread's ID, oldest first."""
        ...

    def record_cash_search(self, record: CashSearchRecord) -> None:
        """Add one cash search try to the record. Records are never changed;
        storage may drop one 30 days after its search."""
        ...

    def cash_search_records(self, since: datetime) -> list[CashSearchRecord]:
        """Every Brief's cash search tries made at or after `since`, oldest
        first."""
        ...

    def save_cash_result(self, brief_id: str, result: CashResult) -> None:
        """Keep what one good cash search returned, under its departure date,
        cabin, route and when it was seen. Earlier results are kept too."""
        ...

    def cash_results(self, brief_id: str) -> list[CashResult]:
        """The Brief's kept cash results, oldest seen first."""
        ...

    def add_cash_notice(self, brief_id: str, notice: str) -> bool:
        """Note that the Brief was told something, such as "allowance on
        2027-05-04". Returns False if it already was, so each notice is
        given once."""
        ...

    def save_stretch_question(self, brief_id: str, question: "StretchQuestion") -> None:
        """Add a Stretch question, or replace the one with its number."""
        ...

    def stretch_questions(self, brief_id: str) -> list["StretchQuestion"]:
        """The Brief's Stretch questions, by number; empty if none."""
        ...
