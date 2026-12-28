"""The seats.aero award source: searches seats.aero's cached data (Pro API).

Copied from award-search-mcp, `award_search/search.py` at commit
aaafe90bea10e10bfc7a12496baf0e9eed0a4e38, and adapted:

- Searches several cabins at once. With one cabin, seats.aero filters by it.
  With more than one, filtering happens here, because seats.aero's `cabins`
  parameter says results "must have these cabins" and may mean all of them.
- Returns every match. The 20-result cap and the summary that made up for it
  are gone, since no model reads this list.
- Doesn't filter by seats, Points Limit or direct-only: building Proposals
  decides what fits a Brief, against Stretches the source doesn't know about.
- Raises AwardSourceError when a call fails, instead of returning a status.
  An empty list always means the search ran and found nothing.
- A search limited to some Loyalty Programs sends them as seats.aero's
  `sources`.
- A search over several origins or destinations sends them comma-separated
  in one call, as the cached search reference allows.
- Taxes keep their currency: seats.aero quotes some programs in EUR or others.

Fixes made to the original are copied across by hand. Note the new commit
above when you do.

Only the cached search endpoint is used: the Pro key is limited to cached
data (ADR 0001).
"""

import json
import logging
import os
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal

from travel_scout.brief import Cabin
from travel_scout.money import Money
from travel_scout.ports import AwardSearch, AwardSeat, AwardSourceError

logger = logging.getLogger(__name__)

API_URL = "https://seats.aero/partnerapi/search"
TIMEOUT_SECONDS = 20

# seats.aero's cabin names, and the letters it puts before its per-cabin
# summary fields (WMileageCost, JAvailable...)
CABIN_NAMES = {
    Cabin.ECONOMY: "economy",
    Cabin.PREMIUM_ECONOMY: "premium",
    Cabin.BUSINESS: "business",
    Cabin.FIRST: "first",
}
CABIN_LETTERS = {
    Cabin.ECONOMY: "Y",
    Cabin.PREMIUM_ECONOMY: "W",
    Cabin.BUSINESS: "J",
    Cabin.FIRST: "F",
}


def api_key_from_environment() -> str | None:
    return os.getenv("SEATS_AERO_API_KEY")


class SeatsAeroAwardSource:
    """An AwardSource backed by seats.aero.

    `api_key` is called for the key on every search, so the key is never kept
    on the object and can come from the environment or from AWS.
    """

    def __init__(
        self,
        api_key: Callable[[], str | None] = api_key_from_environment,
        *,
        urlopen=urllib.request.urlopen,
    ) -> None:
        self._api_key = api_key
        self._urlopen = urlopen

    def search(self, search: AwardSearch) -> list[AwardSeat]:
        if not search.cabins:
            raise ValueError("An award search needs at least one cabin.")
        api_key = (self._api_key() or "").strip()
        if not api_key:
            raise AwardSourceError("SEATS_AERO_API_KEY is not set.")

        response = self._fetch_availability(build_params(search), api_key)
        items = response.get("data")
        if not isinstance(items, list):
            # Without this, an unexpected answer would look like "nothing found"
            raise AwardSourceError("seats.aero sent a response without a list of results.")
        if response.get("hasMore"):
            # take=1000 makes this rare: search picks keep each call to a few
            # airport pairs (search_picks.MAX_ROUTES). Paging through the rest
            # would spend calls the budget doesn't count, so they're left out.
            logger.warning(
                "seats.aero had more results than one call returns (take=1000); "
                "the rest were left out"
            )

        seats = find_award_seats(items, search.cabins)
        seats.sort(key=lambda s: (s.points_per_seat, s.departs_on, s.departs_at or ""))
        return seats

    def _fetch_availability(self, params: dict, api_key: str) -> dict:
        """Call the seats.aero cached search. Messages never include the key."""
        url = f"{API_URL}?{urllib.parse.urlencode(params)}"
        request = urllib.request.Request(
            url, headers={"Partner-Authorization": api_key, "Accept": "application/json"}
        )
        try:
            with self._urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                body = response.read()
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise AwardSourceError(f"seats.aero rejected the API key (HTTP {e.code}).") from e
            if e.code == 429:
                raise AwardSourceError("seats.aero rate limit reached (HTTP 429).") from e
            raise AwardSourceError(f"seats.aero returned an error (HTTP {e.code}).") from e
        except (urllib.error.URLError, TimeoutError) as e:
            raise AwardSourceError("Couldn't reach seats.aero.") from e

        try:
            data = json.loads(body)
        except json.JSONDecodeError as e:
            raise AwardSourceError("seats.aero sent a response that isn't valid JSON.") from e
        if not isinstance(data, dict):
            raise AwardSourceError("seats.aero sent a response in an unexpected format.")
        return data


def build_params(search: AwardSearch) -> dict:
    params = {
        # Comma-delimited when several, per the cached search reference:
        # https://developers.seats.aero/reference/cached-search
        "origin_airport": ",".join(sorted(search.origins)),
        "destination_airport": ",".join(sorted(search.destinations)),
        "start_date": search.first_date.isoformat(),
        "end_date": search.last_date.isoformat(),
        # 0 lets Mixed Cabin flights through, so they can be labeled instead of hidden
        "min_cabin_pct": 0,
        "include_trips": "true",
        "take": 1000,
    }
    if len(search.cabins) == 1:
        [cabin] = search.cabins
        params["cabins"] = CABIN_NAMES[cabin]
    if search.programs:
        # seats.aero calls Loyalty Programs "sources"
        params["sources"] = ",".join(sorted(search.programs))
    return params


def find_award_seats(items: list[dict], cabins: frozenset[Cabin]) -> list[AwardSeat]:
    """Turn availability items into award seats, one per flight and cabin."""
    matches = []
    for item in items:
        departs_on = parse_date(item.get("Date"))
        if departs_on is None:
            continue
        for cabin in cabins:
            letter = CABIN_LETTERS[cabin]
            if not item.get(f"{letter}Available", False):
                continue

            trips = item.get("AvailabilityTrips")
            if not trips:
                # No flight-level data from this program: treat the summary as one flight
                trips = [{
                    "Cabin": CABIN_NAMES[cabin],
                    "RemainingSeats": item.get(f"{letter}RemainingSeats"),
                    "MileageCost": item.get(f"{letter}MileageCost"),
                    "TotalTaxes": item.get(f"{letter}TotalTaxes"),
                    "Carriers": item.get(f"{letter}Airlines"),
                    "Stops": 0 if item.get(f"{letter}Direct") else 1,
                }]

            for trip in trips:
                trip_cabin = trip.get("Cabin")
                if trip_cabin and trip_cabin != CABIN_NAMES[cabin]:
                    continue
                if parse_points(trip.get("MileageCost")) == 0:
                    continue
                matches.append(to_award_seat(item, trip, cabin, departs_on))
    return matches


def parse_points(raw) -> int:
    """Points can come as an int or a string. Returns 0 if missing or unreadable."""
    return int(raw) if str(raw).isdigit() else 0


def parse_date(raw) -> date | None:
    try:
        return date.fromisoformat(raw)
    except (TypeError, ValueError):
        return None


def parse_timestamp(raw) -> datetime | None:
    """A seats.aero UTC timestamp, or None if it's missing or unreadable."""
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None


def to_taxes(item: dict, trip: dict) -> Money | None:
    # seats.aero gives taxes times 100 in every currency, including JPY. 0 means unknown.
    cents = int(trip.get("TotalTaxes") or item.get("TotalTaxes") or 0)
    currency = trip.get("TaxesCurrency") or item.get("TaxesCurrency")
    if not cents or not currency:
        return None
    return Money(Decimal(cents) / 100, currency)


def to_award_seat(item: dict, trip: dict, cabin: Cabin, departs_on: date) -> AwardSeat:
    route = item.get("Route") or {}
    origin = trip.get("OriginAirport") or route.get("OriginAirport", "")
    destination = trip.get("DestinationAirport") or route.get("DestinationAirport", "")
    departs_at = trip.get("DepartsAt")
    arrives_at = trip.get("ArrivesAt")

    return AwardSeat(
        program=item.get("Source") or route.get("Source", ""),
        origin=origin,
        destination=destination,
        departs_on=departs_on,
        cabin=cabin,
        points_per_seat=parse_points(trip.get("MileageCost")),
        taxes_per_seat=to_taxes(item, trip),
        # Some programs (mostly American) report 0 for "count unknown"
        seats_left=int(trip.get("RemainingSeats") or 0) or None,
        # seats.aero marks times with Z, but they're local to each airport
        departs_at=departs_at.removesuffix("Z") if departs_at else None,
        arrives_at=arrives_at.removesuffix("Z") if arrives_at else None,
        airlines=trip.get("Carriers") or "",
        flight_numbers=trip.get("FlightNumbers"),
        stops=int(trip.get("Stops") or 0),
        connections=tuple(trip.get("Connections") or ()),
        mixed_cabin_pct=trip.get("MixedCabinPct") or None,
        last_seen=parse_timestamp(trip.get("UpdatedAt") or item.get("UpdatedAt")),
        booking_link=(
            f"https://seats.aero/search?origin={origin}"
            f"&destination={destination}&date={departs_on.isoformat()}"
        ),
    )
