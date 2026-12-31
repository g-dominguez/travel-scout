"""A Cash Brief's Proposals, built from its kept cash results (#55, spec #51
decisions 7-9).

For each departure date and cabin, each route's latest good search counts.
Their fares are pooled and the 5 cheapest kept, passing over any fare both
dearer and slower than one already kept. Past dates, and searches the Brief
no longer makes since it was changed, drop out. The Cash Limit only flags a
fare, and the Brief's free-text preferences never drop one either.

"Lowest seen" covers the results storage still keeps (30 days)."""

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from travel_scout.brief import Cabin, CashBrief
from travel_scout.cash_allowance import last_departure
from travel_scout.ports import CashFlight, CashResult, CashSearch, CashSearchRecord, CashSegment

KEPT = 5
"""Fares kept per departure date and cabin."""


@dataclass(frozen=True)
class LowestSeen:
    """The lowest price for the whole party seen for a date and cabin in any
    kept search, and the day it was seen."""

    price: Decimal
    currency: str
    on: date


@dataclass(frozen=True)
class CashProposal:
    """One cash fare for every Traveler together."""

    proposal_id: str  # stays the same for the flight across searches
    on: date  # the departure date
    cabin: Cabin  # the cabin searched
    cabin_matches: bool  # False: Google listed a fare in another cabin
    price: Decimal  # for the whole party
    per_person: Decimal  # the party's price shared evenly, to the cent
    currency: str
    over_cash_limit: bool  # only ever for a USD price
    stops: int
    duration_minutes: int | None
    departs_at: str | None  # local time at the origin
    arrives_at: str | None  # local time at the destination
    segments: tuple[CashSegment, ...]
    price_level: str | None  # Google's "low", "typical" or "high"
    search_url: str  # the Google Flights search
    seen_at: datetime  # UTC
    lowest_seen: LowestSeen | None
    as_of: date | None = None  # the day seen, when a newer try of its search failed


@dataclass(frozen=True)
class CabinProposals:
    cabin: Cabin
    proposals: tuple[CashProposal, ...]  # cheapest first


@dataclass(frozen=True)
class CashDay:
    day: date  # the departure date
    cabins: tuple[CabinProposals, ...]  # in the Brief's order of preference


@dataclass(frozen=True)
class CheapestPick:
    """The lowest USD price in the first-choice cabin, or in any cabin when
    the first has none."""

    proposal_id: str
    cabin: str | None  # e.g. "premium economy", when not the first-choice cabin


@dataclass(frozen=True)
class CashProposals:
    days: tuple[CashDay, ...]  # in date order
    cheapest: CheapestPick | None = None  # None when no Proposal is priced in USD


def cash_proposals(
    brief: CashBrief,
    results: Sequence[CashResult],
    records: Sequence[CashSearchRecord],
    today: date,
) -> CashProposals:
    latest: dict[CashSearch, CashResult] = {}
    for found in results:
        if _still_made(brief, found.search, today):
            latest[found.search] = found  # results come oldest first
    lowest = _lowest_seen(results)
    last_failed: dict[CashSearch, datetime] = {}
    for record in records:
        if record.failure:
            last_failed[record.search] = max(record.at, last_failed.get(record.search, record.at))
    by_day: dict[date, dict[Cabin, list[CashProposal]]] = {}
    for search, found in latest.items():
        by_day.setdefault(search.on, {}).setdefault(search.cabin, []).extend(
            _proposal(
                brief,
                found,
                f,
                lowest.get((search.on, search.cabin, f.currency)),
                stale=last_failed.get(search, found.seen_at) > found.seen_at,
            )
            for f in found.result.flights
        )
    days = tuple(
        CashDay(
            day=day,
            cabins=tuple(
                CabinProposals(cabin, tuple(_keep(cabins[cabin])))
                for cabin in brief.acceptable_cabins
                if cabin in cabins
            ),
        )
        for day, cabins in sorted(by_day.items())
    )
    return CashProposals(days, _cheapest(brief, days))


def _still_made(brief: CashBrief, search: CashSearch, today: date) -> bool:
    """Whether the Brief, as it is now, still makes the search: a departure
    date not passed, in its window, in a cabin and on a route it has."""
    return (
        max(today, brief.leave_no_earlier_than) <= search.on <= last_departure(brief)
        and search.cabin in brief.acceptable_cabins
        and search.origin in brief.origin.search_ids
        and search.destination in brief.destination.search_ids
    )


def _cheapest(brief: CashBrief, days: tuple[CashDay, ...]) -> CheapestPick | None:
    """Ties go to fewer stops, then the shorter flight. A price in another
    currency can't be compared, so is never picked."""
    priced = [
        p
        for day in days
        for cabin in day.cabins
        for p in cabin.proposals
        if p.currency == "USD"
    ]
    first = [p for p in priced if p.cabin == brief.acceptable_cabins[0] and p.cabin_matches]
    pool = first or priced
    if not pool:
        return None
    best = min(pool, key=lambda p: (p.price, p.stops, p.duration_minutes or 10**9))
    return CheapestPick(best.proposal_id, None if first else _cabin_words(best))


def _cabin_words(p: CashProposal) -> str:
    if p.cabin_matches:
        return p.cabin.value
    flown = dict.fromkeys(s.cabin.replace("_", " ") for s in p.segments if s.cabin)
    return " + ".join(flown) or "another cabin"


def _proposal(
    brief: CashBrief,
    found: CashResult,
    f: CashFlight,
    lowest: LowestSeen | None,
    *,
    stale: bool,
) -> CashProposal:
    limit = brief.cash_limit_usd
    return CashProposal(
        proposal_id=_proposal_id(found.search.on, found.search.cabin, f),
        on=found.search.on,
        cabin=found.search.cabin,
        cabin_matches=f.cabin_matches,
        price=f.price,
        per_person=(f.price / brief.party.total).quantize(Decimal("0.01")),
        currency=f.currency,
        over_cash_limit=limit is not None and f.currency == "USD" and f.price > limit,
        stops=f.stops,
        duration_minutes=f.duration_minutes,
        departs_at=f.segments[0].departs_at if f.segments else None,
        arrives_at=f.segments[-1].arrives_at if f.segments else None,
        segments=f.segments,
        price_level=found.result.price_level,
        search_url=found.result.search_url,
        seen_at=found.seen_at,
        lowest_seen=lowest,
        as_of=found.seen_at.date() if stale else None,
    )


def _proposal_id(on: date, cabin: Cabin, f: CashFlight) -> str:
    """A short ID made from the flight, its departure date and the cabin
    searched, the same whichever search found it."""
    flights = ",".join(f"{s.airline}{s.flight_number}@{s.departs_at}" for s in f.segments)
    text = f"cash|{on.isoformat()}|{cabin.value}|{flights}"
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def _lowest_seen(results: Sequence[CashResult]) -> dict[tuple, LowestSeen]:
    """By departure date, cabin and currency: the lowest price any kept
    search found in the cabin asked for, first seen."""
    lowest: dict[tuple, LowestSeen] = {}
    for found in results:
        for f in found.result.flights:
            if not f.cabin_matches:
                continue
            key = (found.search.on, found.search.cabin, f.currency)
            if key not in lowest or f.price < lowest[key].price:
                lowest[key] = LowestSeen(f.price, f.currency, found.seen_at.date())
    return lowest


def _keep(flights: list[CashProposal]) -> list[CashProposal]:
    """The cheapest `KEPT`, passing over any both dearer and slower than one
    already kept."""
    kept: list[CashProposal] = []
    for f in sorted(flights, key=_cheapest_first):
        if len(kept) == KEPT:
            break
        if not any(_beats(k, f) for k in kept):
            kept.append(f)
    return kept


def _cheapest_first(p: CashProposal) -> tuple:
    """USD first (Google can answer in another currency), then by price,
    then the shorter flight."""
    return (p.currency != "USD", p.currency, p.price, p.duration_minutes or 10**9)


def _beats(a: CashProposal, b: CashProposal) -> bool:
    return (
        a.currency == b.currency
        and a.price < b.price
        and a.duration_minutes is not None
        and b.duration_minutes is not None
        and a.duration_minutes < b.duration_minutes
    )
