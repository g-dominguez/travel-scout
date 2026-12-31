"""Positioning: the travel and stays that connect the award flight to the
journey (ADR 0004).

The model only chooses which Positioning to price: by flight or by train,
and on which day. Everything else is plain code: the days allowed, the
4-hour minimum layover for separate tickets, extra nights, pricing a
Positioning flight both as an award and in cash, and saved prices.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import Enum
from itertools import product

from travel_scout.brief import Brief
from travel_scout.money import Money
from travel_scout.ports import (
    AwardSeat,
    Clock,
    Fare,
    Model,
    PositioningPriceError,
    PositioningPrices,
    Price,
    Storage,
)
from travel_scout.proposal import (
    GroupChoice,
    PartKind,
    PositioningPart,
    Proposal,
    total_taxes,
)
from travel_scout.proposal_builder import SEPARATE_TICKETS, award_choices
from travel_scout.transfer_partners import TransferPartnerList

MIN_LAYOVER = timedelta(hours=4)
"""Between flights on separate tickets, unless there is an overnight."""

FARES_AND_STAYS_KEPT = timedelta(hours=24)
NO_FARES_KEPT = timedelta(hours=6)
"""A fare lookup that found nothing may have been a bad answer (#60)."""
TRAIN_ESTIMATES_KEPT = timedelta(days=7)

# --- What to price: the model's picks, checked by code -----------------------


class By(Enum):
    FLIGHT = "flight"
    TRAIN = "train"


@dataclass(frozen=True)
class Pick:
    """How and on which day to travel one end of the Positioning."""

    by: By
    on: date
    # Trains only: place names for the web search, e.g. "Boston" and "New York".
    from_place: str | None = None
    to_place: str | None = None


@dataclass(frozen=True)
class Picks:
    """What to price for one Proposal. None where no Positioning is needed."""

    start: Pick | None
    end: Pick | None


def arrival_day(proposal: Proposal) -> date:
    """The local day the award flight lands. The departure day when the
    source gave no arrival time."""
    if proposal.arrives_at:
        return date.fromisoformat(proposal.arrives_at[:10])
    return proposal.departs_on


def start_days(brief: Brief, proposal: Proposal) -> tuple[date, date]:
    """The days the Travelers may travel to the award flight's airport."""
    return brief.leave_no_earlier_than, proposal.departs_on


def end_days(brief: Brief, proposal: Proposal) -> tuple[date, date]:
    """The days the Travelers may travel on from the award flight's airport:
    no later than "arrive by" plus its Stretch."""
    last = brief.arrive_by + timedelta(days=brief.arrive_by_stretch_days)
    return arrival_day(proposal), last


def default_picks(brief: Brief, proposal: Proposal) -> Picks:
    """By flight, on the day of the award flight: no extra nights."""
    start = end = None
    if proposal.origin != brief.origin:
        start = Pick(By.FLIGHT, proposal.departs_on)
    if proposal.destination != brief.destination:
        end = Pick(By.FLIGHT, arrival_day(proposal))
    return Picks(start, end)


def positioning_prompt(brief: Brief, proposals: list[Proposal]) -> str:
    travelers = sum(len(g.travelers) for g in brief.booking_groups)
    lines = [
        "You choose which Positioning to price for award flight Proposals.",
        f"{travelers} Travelers start at {brief.origin} no earlier than "
        f"{brief.leave_no_earlier_than} and must reach {brief.destination} "
        f"by {brief.arrive_by}.",
        "For each end that needs Positioning, choose \"flight\" or \"train\" "
        "and the day to travel, within the days allowed. Travelling a day "
        "early to the award flight, or a day after it lands, adds extra "
        "nights. A flight on the award flight's own day needs 4 hours "
        "between flights. For a train, also give the two places by name "
        "for a web search.",
        "",
        "Proposals:",
    ]
    for number, proposal in enumerate(proposals, start=1):
        lines.append(
            f"{number}. Award flight {proposal.origin} to {proposal.destination}, "
            f"leaves {proposal.departs_at or proposal.departs_on}, "
            f"lands {proposal.arrives_at or 'time not given'}."
        )
        picks = default_picks(brief, proposal)
        if picks.start:
            first, last = start_days(brief, proposal)
            lines.append(
                f"   start: {brief.origin} to {proposal.origin}, "
                f"travel between {first} and {last}"
            )
        if picks.end:
            first, last = end_days(brief, proposal)
            lines.append(
                f"   end: {proposal.destination} to {brief.destination}, "
                f"travel between {first} and {last}"
            )
    lines += [
        "",
        "Reply with JSON only, like:",
        '{"proposals": [{"proposal": 1, '
        '"start": {"by": "train", "on": "YYYY-MM-DD", "from": "Boston", "to": "New York"}, '
        '"end": {"by": "flight", "on": "YYYY-MM-DD"}}]}',
    ]
    return "\n".join(lines)


def choose_positioning(
    model: Model, brief: Brief, proposals: list[Proposal]
) -> list[Picks]:
    """Ask the model once which Positioning to price for each Proposal."""
    reply = model.respond(positioning_prompt(brief, proposals))
    return read_picks(reply, brief, proposals)


def read_picks(reply: str, brief: Brief, proposals: list[Proposal]) -> list[Picks]:
    """The model's picks, one per Proposal. A pick that is missing, can't be
    read, or falls outside the days allowed is replaced by the default."""
    picks = [default_picks(brief, p) for p in proposals]
    try:
        data = json.loads(reply[reply.index("{") : reply.rindex("}") + 1])
        items = data["proposals"]
    except (ValueError, KeyError, TypeError):
        return picks
    if not isinstance(items, list):
        return picks
    for item in items:
        if not isinstance(item, dict):
            continue
        number = item.get("proposal")
        if not isinstance(number, int) or not 1 <= number <= len(proposals):
            continue
        proposal = proposals[number - 1]
        default = picks[number - 1]
        start = default.start and _read_pick(
            item.get("start"), *start_days(brief, proposal), default.start
        )
        end = default.end and _read_pick(
            item.get("end"), *end_days(brief, proposal), default.end
        )
        picks[number - 1] = Picks(start, end)
    return picks


def _read_pick(raw, first: date, last: date, default: Pick) -> Pick:
    if not isinstance(raw, dict):
        return default
    try:
        by = By(raw.get("by"))
        on = date.fromisoformat(raw.get("on"))
    except (ValueError, TypeError):
        return default
    if not first <= on <= last:
        return default
    return Pick(by, on, _place(raw.get("from")), _place(raw.get("to")))


def _place(raw) -> str | None:
    if isinstance(raw, str) and 0 < len(raw.strip()) <= 80:
        return raw.strip()
    return None


# --- Saved prices -----------------------------------------------------------


class SavedPrices:
    """Positioning prices, reused across Proposals and builds: fares and
    stays for 24 hours, train estimates for 7 days. Lookups that found
    nothing are saved too, but a flight lookup with no fares only for 6
    hours; failed calls are not saved."""

    def __init__(self, prices: PositioningPrices, storage: Storage, clock: Clock):
        self._prices = prices
        self._storage = storage
        self._clock = clock

    def flight_fares(self, origin, destination, on, travelers) -> list[Fare]:
        key = ("flight_fares", origin, destination, on.isoformat(), travelers)
        return self._saved(
            key,
            lambda fares: FARES_AND_STAYS_KEPT if fares else NO_FARES_KEPT,
            lambda: self._prices.flight_fares(origin, destination, on, travelers),
        )

    def stay(self, airport, check_in, nights, travelers) -> Price | None:
        key = ("stay", airport, check_in.isoformat(), nights, travelers)
        return self._saved(
            key,
            lambda _: FARES_AND_STAYS_KEPT,
            lambda: self._prices.stay(airport, check_in, nights, travelers),
        )

    def train_estimate(self, origin, destination) -> Price | None:
        key = ("train_estimate", origin, destination)
        return self._saved(
            key,
            lambda _: TRAIN_ESTIMATES_KEPT,
            lambda: self._prices.train_estimate(origin, destination),
        )

    def _saved(self, key: tuple, kept: Callable[..., timedelta], look_up: Callable):
        """`kept` says how long a value found is reused."""
        now = self._clock.now()
        saved = self._storage.positioning_price(key)
        if saved is not None:
            value, saved_at = saved
            if now - saved_at < kept(value):
                return value
        value = look_up()
        self._storage.save_positioning_price(key, value, now)
        return value


# --- Pricing ----------------------------------------------------------------

AwardFlights = Callable[[str, str, date], list[AwardSeat]]
"""Award seats on a route on one day, within the call budget. Empty when
there are none, the call failed, or the budget is spent."""


class PositioningPricer:
    def __init__(
        self,
        brief: Brief,
        prices: PositioningPrices,
        award_flights: AwardFlights,
        transfer_partners: TransferPartnerList,
    ) -> None:
        self._brief = brief
        self._prices = prices
        self._award_flights = award_flights
        self._partners = transfer_partners
        self._travelers = sum(len(g.travelers) for g in brief.booking_groups)

    def options(
        self, proposal: Proposal, picks: Picks
    ) -> tuple[tuple[PositioningPart, ...], ...]:
        """Each way to do the Positioning for one Proposal, parts in travel
        order. A flight end that can be paid either way, with an award or a
        cash fare, splits it in two; with both ends split, four ways."""
        start = self._start(proposal, picks.start) if picks.start else [[]]
        end = self._end(proposal, picks.end) if picks.end else [[]]
        return tuple(tuple(a + b) for a, b in product(start, end))

    def _start(self, proposal: Proposal, pick: Pick) -> list[list[PositioningPart]]:
        origin, destination = self._brief.origin, proposal.origin
        award_day = proposal.departs_on
        award_leaves = _local(proposal.departs_at)

        def fits(departs_at: str | None, arrives_at: str | None) -> bool:
            """Lands the day before the award flight (an overnight), or at
            least 4 hours before it leaves."""
            arrives = _local(arrives_at)
            if arrives is None:
                return False
            if arrives.date() < award_day:
                return True
            return award_leaves is not None and arrives + MIN_LAYOVER <= award_leaves

        if pick.by == By.TRAIN:
            legs = [(self._train(origin, destination, pick), pick.on)]
        else:
            days = [pick.on]
            if pick.on == award_day and pick.on - timedelta(days=1) >= (
                self._brief.leave_no_earlier_than
            ):
                days.append(pick.on - timedelta(days=1))
            legs = self._flights(origin, destination, days, fits)
        ways = []
        for leg, day in legs:
            nights = (award_day - day).days
            stay = [self._stay(destination, day, nights)] if nights > 0 else []
            ways.append([leg, *stay])
        return ways

    def _end(self, proposal: Proposal, pick: Pick) -> list[list[PositioningPart]]:
        origin, destination = proposal.destination, self._brief.destination
        landed_on = arrival_day(proposal)
        award_lands = _local(proposal.arrives_at)

        def fits(departs_at: str | None, arrives_at: str | None) -> bool:
            """Leaves the day after the award flight lands (an overnight), or
            at least 4 hours after it lands."""
            leaves = _local(departs_at)
            if leaves is None:
                return False
            if leaves.date() > landed_on:
                return True
            return award_lands is not None and award_lands + MIN_LAYOVER <= leaves

        if pick.by == By.TRAIN:
            legs = [(self._train(origin, destination, pick), pick.on)]
        else:
            _, last = end_days(self._brief, proposal)
            days = [pick.on]
            if pick.on == landed_on and pick.on + timedelta(days=1) <= last:
                days.append(pick.on + timedelta(days=1))
            legs = self._flights(origin, destination, days, fits)
        ways = []
        for leg, day in legs:
            nights = (day - landed_on).days
            stay = [self._stay(origin, landed_on, nights)] if nights > 0 else []
            ways.append([*stay, leg])
        return ways

    def _flights(
        self, origin: str, destination: str, days: list[date], fits
    ) -> list[tuple[PositioningPart, date]]:
        """The cheapest cash fare on the first of the days with one that
        fits, and an award, if every Booking Group can book one, on the first
        of the days with one that fits. With neither, one flight with no
        price, marked as a failed lookup if a cash lookup failed, since it
        might have found one."""
        found: list[tuple[PositioningPart, date]] = []
        failed = False
        for day in days:
            try:
                part = self._cash_flight(origin, destination, day, fits)
            except PositioningPriceError:
                failed, part = True, None
            if part is not None:
                found.append((part, day))
                break
        for day in days:
            part = self._award_flight(origin, destination, day, fits)
            if part is not None:
                found.append((part, day))
                break
        if found:
            return found
        missing = PositioningPart(
            PartKind.FLIGHT, origin, destination, days[0], cost=None,
            labels=(SEPARATE_TICKETS,), lookup_failed=failed,
        )
        return [(missing, days[0])]

    def _award_flight(self, origin, destination, day, fits) -> PositioningPart | None:
        seats = [
            s
            for s in self._award_flights(origin, destination, day)
            if fits(s.departs_at, s.arrives_at)
        ]
        options = award_choices(self._brief, seats, self._partners)
        if not options:
            return None
        choices, first = min(options, key=lambda o: _points(o[0]))
        taxes = total_taxes(choices)
        return PositioningPart(
            PartKind.FLIGHT,
            origin,
            destination,
            day,
            cost=taxes,
            sources=tuple(dict.fromkeys(c.booking_link for c in choices if c.booking_link)),
            labels=("award", SEPARATE_TICKETS),
            departs_at=first.departs_at,
            arrives_at=first.arrives_at,
            flight_numbers=first.flight_numbers,
            choices=tuple(choices),
        )

    def _cash_flight(self, origin, destination, day, fits) -> PositioningPart | None:
        """The cheapest cash fare that fits, or None. Raises
        PositioningPriceError if the lookup failed."""
        fares = self._prices.flight_fares(origin, destination, day, self._travelers)
        fitting = [f for f in fares if fits(f.departs_at, f.arrives_at)]
        if not fitting:
            return None
        fare = min(fitting, key=lambda f: f.price.usd)
        return PositioningPart(
            PartKind.FLIGHT,
            origin,
            destination,
            day,
            cost=Money(fare.price.usd, "USD"),
            sources=fare.price.sources,
            labels=(SEPARATE_TICKETS,),
            departs_at=fare.departs_at,
            arrives_at=fare.arrives_at,
            flight_numbers=fare.flight_numbers,
        )

    def _train(self, origin: str, destination: str, pick: Pick) -> PositioningPart:
        failed = False
        try:
            price = self._prices.train_estimate(
                pick.from_place or origin, pick.to_place or destination
            )
        except PositioningPriceError:
            price, failed = None, True
        cost = Money(price.usd * self._travelers, "USD") if price else None
        return PositioningPart(
            PartKind.TRAIN,
            origin,
            destination,
            pick.on,
            cost=cost,
            sources=price.sources if price else (),
            labels=("estimate",),
            lookup_failed=failed,
        )

    def _stay(self, airport: str, check_in: date, nights: int) -> PositioningPart:
        failed = False
        try:
            price = self._prices.stay(airport, check_in, nights, self._travelers)
        except PositioningPriceError:
            price, failed = None, True
        return PositioningPart(
            PartKind.STAY,
            airport,
            airport,
            check_in,
            cost=Money(price.usd, "USD") if price else None,
            sources=price.sources if price else (),
            nights=nights,
            lookup_failed=failed,
        )


def _local(raw: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(raw)
    except (TypeError, ValueError):
        return None


def _points(choices: list[GroupChoice]) -> int:
    return sum(c.points_per_seat * c.seats for c in choices)
