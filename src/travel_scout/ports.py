"""The ports the Engine depends on. Each has a real adapter (added later) and an
in-memory fake in `travel_scout.fakes`.

These interfaces are the thinnest that the Engine tracer needs. They grow as
later stages use them.
"""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Protocol

from travel_scout.brief import BriefHistory, Cabin
from travel_scout.proposal import Proposal


# --- Award source -----------------------------------------------------------


@dataclass(frozen=True)
class AwardSearch:
    """One award search: a route over a range of departure dates."""

    origin: str
    destination: str
    first_date: date
    last_date: date


@dataclass(frozen=True)
class AwardSeat:
    """Award availability for one route, date, cabin and Loyalty Program."""

    program: str
    origin: str
    destination: str
    departs_on: date
    cabin: Cabin
    points_per_seat: int
    taxes_per_seat_usd: Decimal
    seats_left: int | None  # None when the source doesn't say


class AwardSource(Protocol):
    def search(self, search: AwardSearch) -> list[AwardSeat]:
        """Award seats matching the search. Raises if the call failed."""
        ...


# --- Positioning price source (ADR 0004) ------------------------------------


@dataclass(frozen=True)
class Price:
    usd: Decimal
    source_url: str
    is_estimate: bool = False


class PositioningPrices(Protocol):
    def flight_fare(self, origin: str, destination: str, on: date) -> Price | None:
        """The cash fare for one seat, or None if no fare was found."""
        ...

    def stay(self, city: str, check_in: date, nights: int) -> Price | None:
        """The cash price of one room for the nights, or None if none was found."""
        ...

    def train_estimate(self, origin: str, destination: str) -> Price | None:
        """An estimated train fare for one seat, or None if none was found."""
        ...


# --- Model ------------------------------------------------------------------


class Model(Protocol):
    def respond(self, prompt: str) -> str:
        """The model's reply to one prompt."""
        ...


# --- Mailer -----------------------------------------------------------------


@dataclass(frozen=True)
class Email:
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


class SpendMeter(Protocol):
    def spent_this_month_usd(self) -> Decimal:
        """What Bedrock, AWS and Firecrawl have cost so far this month."""
        ...


# --- Storage ----------------------------------------------------------------


class Storage(Protocol):
    def add_brief(self, history: BriefHistory) -> str:
        """Store a new Brief's history and return its ID."""
        ...

    def brief(self, brief_id: str) -> BriefHistory: ...

    def save_brief(self, brief_id: str, history: BriefHistory) -> None: ...

    def brief_ids(self) -> list[str]: ...

    def save_award_seats(self, brief_id: str, seats: list[AwardSeat]) -> None:
        """Replace the latest award seats found for a Brief."""
        ...

    def award_seats(self, brief_id: str) -> list[AwardSeat]: ...

    def save_proposals(self, brief_id: str, proposals: list[Proposal]) -> None: ...

    def proposals(self, brief_id: str) -> list[Proposal]: ...
