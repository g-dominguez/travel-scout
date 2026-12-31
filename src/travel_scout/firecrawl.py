"""The Firecrawl sources: Positioning prices (ADR 0004) and cash fares for
Cash Briefs (#51). Both share one `FirecrawlClient`.

Uses Firecrawl's v2 API:

- Flights: Google Flights through Alexandria (`POST /v2/scrape` with an
  `alexandria` body, provider `flights-google-com`, capability
  `flights/search_flights`). Fares are for every Traveler together.
- Stays: Booking.com through Alexandria (provider `booking-com`, capability
  `hotels/search`), searched near the airport.
- Trains: Firecrawl web search (`POST /v2/search`). There is no rail fare
  source, so the model reads the results and gives an estimate in USD,
  which is marked as one and keeps the links it came from.

- Cash fares: Google Flights through Alexandria, as for Positioning flights,
  with the whole party, any cabin and Google's filters.
- Places: Google Flights' place suggestions (capability
  `flights/suggest_places`), which turn a city name in a Cash Brief into a
  Google city code.

A Positioning lookup that Google blocks or Firecrawl rate-limits is tried
once more after a short wait: on the first live Brief, routes that failed
this way answered normally when asked again (#60).

Every call's credits, failed calls included when Firecrawl reports them, are
passed to `on_credits`, so they can be kept per day and use and counted
toward the spend cap. The API key is read on every call, never kept, and
never put in a message.
"""

import json
import logging
import math
import os
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from travel_scout.ports import (
    CashFareError,
    CashFareResult,
    CashFlight,
    CashSegment,
    Fare,
    Model,
    ModelError,
    Party,
    PlaceLookupError,
    PlaceSuggestion,
    PositioningPriceError,
    Price,
)

logger = logging.getLogger(__name__)

API_URL = "https://api.firecrawl.dev/v2"
TIMEOUT_SECONDS = 60
SEARCH_RESULTS = 5
CASH_RESULTS = 50  # the most Google's first results page gives
RETRY_WAIT_SECONDS = 5
TRIED_AGAIN = (CashFareError.BLOCKED, CashFareError.RATE_LIMITED)


def api_key_from_environment() -> str | None:
    return os.getenv("FIRECRAWL_API_KEY")


class FirecrawlError(Exception):
    """A Firecrawl call failed. `kind` is one of CashFareError's kinds."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


class FirecrawlClient:
    """Calls Firecrawl's v2 API and reports each call's credits to
    `on_credits`. `api_key` is called for the key on every request, so the key
    can come from the environment or from AWS."""

    def __init__(
        self,
        api_key: Callable[[], str | None],
        *,
        urlopen=urllib.request.urlopen,
        on_credits: Callable[[int], None] = lambda credits: None,
    ) -> None:
        self._api_key = api_key
        self._urlopen = urlopen
        self._on_credits = on_credits
        self.credits_used = 0

    def spent(self, credits) -> int:
        credits = int(credits or 0)
        self.credits_used += credits
        if credits:
            self._on_credits(credits)
        return credits

    def run(self, provider: str, capability: str, options: dict) -> tuple[dict, int]:
        """Run one Alexandria capability. Returns its data and its credits.
        A failed result's credits are counted before the error is raised."""
        response = self.post(
            "/scrape",
            {"alexandria": {"provider": provider, "capability": capability, "options": options}},
        )
        results = (response.get("data") or {}).get("alexandria")
        if not isinstance(results, list) or not results:
            raise FirecrawlError(
                CashFareError.OTHER, f"Firecrawl sent no result from {provider}."
            )
        [result] = results[:1]
        credits = self.spent(result.get("creditsCost"))
        if result.get("error"):
            error = result["error"]
            code = error.get("code") if isinstance(error, dict) else error
            kind = CashFareError.BLOCKED if code == "upstream_blocked" else CashFareError.OTHER
            raise FirecrawlError(kind, f"{provider} failed in Firecrawl ({code}).")
        data = result.get("data")
        if not isinstance(data, dict):
            raise FirecrawlError(
                CashFareError.OTHER, f"Firecrawl sent no data from {provider}."
            )
        return data, credits

    def post(self, path: str, body: dict) -> dict:
        """POST to Firecrawl. Messages never include the key."""
        api_key = (self._api_key() or "").strip()
        if not api_key:
            raise FirecrawlError(CashFareError.OTHER, "FIRECRAWL_API_KEY is not set.")
        request = urllib.request.Request(
            f"{API_URL}{path}",
            data=json.dumps(body).encode(),
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with self._urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                raw = response.read()
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise FirecrawlError(
                    CashFareError.OTHER, f"Firecrawl rejected the API key (HTTP {e.code})."
                ) from None
            if e.code == 402:
                raise FirecrawlError(
                    CashFareError.OUT_OF_CREDITS, "Firecrawl is out of credits (HTTP 402)."
                ) from None
            if e.code == 429:
                raise FirecrawlError(
                    CashFareError.RATE_LIMITED, "Firecrawl rate limit reached (HTTP 429)."
                ) from None
            raise FirecrawlError(
                CashFareError.OTHER, f"Firecrawl returned an error (HTTP {e.code})."
            ) from None
        except (urllib.error.URLError, TimeoutError):
            raise FirecrawlError(CashFareError.OTHER, "Couldn't reach Firecrawl.") from None
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            raise FirecrawlError(
                CashFareError.OTHER, "Firecrawl sent a response that isn't valid JSON."
            ) from None
        if not isinstance(data, dict) or not data.get("success"):
            raise FirecrawlError(
                CashFareError.OTHER, "Firecrawl said the request didn't succeed."
            )
        return data


class FirecrawlPositioningPrices:
    """A PositioningPrices backed by Firecrawl.

    `api_key` is called for the key on every request, so the key can come
    from the environment or from AWS. `model` reads web search results for
    train estimates. A call that is blocked or rate-limited is tried once
    more after `sleep(RETRY_WAIT_SECONDS)`.
    """

    def __init__(
        self,
        api_key: Callable[[], str | None] = api_key_from_environment,
        *,
        model: Model,
        urlopen=urllib.request.urlopen,
        on_credits: Callable[[int], None] = lambda credits: None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._client = FirecrawlClient(api_key, urlopen=urlopen, on_credits=on_credits)
        self._model = model
        self._sleep = sleep

    @property
    def credits_used(self) -> int:
        return self._client.credits_used

    def flight_fares(
        self, origin: str, destination: str, on: date, travelers: int
    ) -> list[Fare]:
        data = self._run(
            "flights-google-com",
            "flights/search_flights",
            {
                "origin": origin,
                "destination": destination,
                "departure_date": on.isoformat(),
                "adults": travelers,
                "cabin_class": "economy",
                "currency": "USD",
                "limit": 20,
            },
        )
        source_url = data.get("search_url") or "https://www.google.com/travel/flights"
        fares = []
        for flight in data.get("flights") or []:
            price = flight.get("price") or {}
            segments = flight.get("segments") or []
            usd = _decimal(price.get("amount"))
            if price.get("currency") != "USD" or usd is None or not segments:
                continue
            fares.append(
                Fare(
                    Price(usd, source_url),
                    departs_at=segments[0].get("departure_local"),
                    arrives_at=segments[-1].get("arrival_local"),
                    flight_numbers=", ".join(
                        f"{s.get('airline', '')}{s.get('flight_number', '')}"
                        for s in segments
                    ),
                )
            )
        return fares

    def stay(
        self, airport: str, check_in: date, nights: int, travelers: int
    ) -> Price | None:
        data = self._run(
            "booking-com",
            "hotels/search",
            {
                "query": f"{airport} airport",
                "checkin": check_in.isoformat(),
                "checkout": (check_in + timedelta(days=nights)).isoformat(),
                "adults": travelers,
                "rooms": math.ceil(travelers / 2),
                "currency": "USD",
                "rows": 25,
            },
        )
        prices = []
        for result in data.get("results") or []:
            if result.get("is_sold_out") or not result.get("url"):
                continue
            # Prefer the price with taxes and charges Booking.com leaves out
            price = result.get("price_including_excluded_charges") or result.get("price")
            if not price or price.get("currency") != "USD":
                continue
            usd = _decimal(price.get("amount"))
            if usd is not None and usd > 0:
                prices.append(Price(usd, result["url"]))
        return min(prices, key=lambda p: p.usd, default=None)

    def train_estimate(self, origin: str, destination: str) -> Price | None:
        response = self._post(
            "/search",
            {
                "query": f"train from {origin} to {destination} one-way ticket price",
                "limit": SEARCH_RESULTS,
            },
        )
        self._client.spent(response.get("creditsUsed"))
        hits = [
            hit
            for hit in ((response.get("data") or {}).get("web") or [])
            if isinstance(hit, dict) and hit.get("url")
        ]
        if not hits:
            return None
        try:
            reply = self._model.respond(_train_prompt(origin, destination, hits))
        except ModelError as e:
            logger.warning("Train estimate: %s", e)
            raise PositioningPriceError(
                f"The model couldn't read the train search results ({e})"
            ) from None
        return _read_estimate(reply, [hit["url"] for hit in hits])

    def _run(self, provider: str, capability: str, options: dict) -> dict:
        return self._twice(lambda: self._client.run(provider, capability, options)[0])

    def _post(self, path: str, body: dict) -> dict:
        return self._twice(lambda: self._client.post(path, body))

    def _twice(self, call: Callable[[], dict]) -> dict:
        """The call, tried once more after a wait if it was blocked or
        rate-limited."""
        try:
            return call()
        except FirecrawlError as e:
            if e.kind not in TRIED_AGAIN:
                raise PositioningPriceError(str(e)) from None
            logger.info("%s Trying once more in %s seconds.", e, RETRY_WAIT_SECONDS)
        self._sleep(RETRY_WAIT_SECONDS)
        try:
            return call()
        except FirecrawlError as e:
            raise PositioningPriceError(str(e)) from None


class FirecrawlCashFares:
    """A CashFares backed by Firecrawl's Google Flights search. Fares are for
    the whole Party, asked for in USD."""

    def __init__(
        self,
        api_key: Callable[[], str | None] = api_key_from_environment,
        *,
        urlopen=urllib.request.urlopen,
        on_credits: Callable[[int], None] = lambda credits: None,
    ) -> None:
        self._client = FirecrawlClient(api_key, urlopen=urlopen, on_credits=on_credits)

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
        options = {
            "origin": origin,
            "destination": destination,
            "departure_date": on.isoformat(),
            "cabin_class": cabin,
            "adults": party.adults,
            "children": party.children,
            "infants_in_seat": party.infants_in_seat,
            "infants_on_lap": party.infants_on_lap,
            "currency": "USD",
            "limit": CASH_RESULTS,
        }
        if max_stops is not None:
            options["max_stops"] = max_stops
        if airlines:
            options["airlines"] = list(airlines)
        if avoid_connections:
            options["connecting_airports"] = {"exclude": list(avoid_connections)}
        try:
            data, credits = self._client.run(
                "flights-google-com", "flights/search_flights", options
            )
        except FirecrawlError as e:
            raise CashFareError(e.kind, str(e)) from None
        insights = data.get("price_insights") or {}
        return CashFareResult(
            flights=tuple(
                flight
                for raw in data.get("flights") or []
                if (flight := _cash_flight(raw)) is not None
            ),
            price_level=insights.get("price_level") or None,
            lowest_price=_decimal(insights.get("lowest_price")),
            search_url=data.get("search_url") or "https://www.google.com/travel/flights",
            credits=credits,
        )


class FirecrawlPlaces:
    """A PlaceFinder backed by Google Flights' place suggestions."""

    def __init__(
        self,
        api_key: Callable[[], str | None] = api_key_from_environment,
        *,
        urlopen=urllib.request.urlopen,
        on_credits: Callable[[int], None] = lambda credits: None,
    ) -> None:
        self._client = FirecrawlClient(api_key, urlopen=urlopen, on_credits=on_credits)

    def suggest(self, query: str) -> list[PlaceSuggestion]:
        try:
            data, _ = self._client.run(
                "flights-google-com", "flights/suggest_places", {"query": query}
            )
        except FirecrawlError as e:
            raise PlaceLookupError(str(e)) from None
        found = []
        for raw in data.get("places") or []:
            if not isinstance(raw, dict) or not raw.get("id") or not raw.get("kind"):
                continue
            found.append(
                PlaceSuggestion(
                    id=str(raw["id"]),
                    kind=str(raw["kind"]),
                    name=str(raw.get("name") or raw["id"]),
                    city=str(raw.get("city") or ""),
                )
            )
        return found


def _cash_flight(raw) -> CashFlight | None:
    """One itinerary, or None if it has no price or no segments."""
    if not isinstance(raw, dict):
        return None
    price = raw.get("price") or {}
    amount = _decimal(price.get("amount"))
    segments = [s for s in raw.get("segments") or [] if isinstance(s, dict)]
    if amount is None or not price.get("currency") or not segments:
        return None
    duration = raw.get("duration_minutes")
    return CashFlight(
        price=amount,
        currency=price["currency"],
        stops=int(raw.get("stops") or len(segments) - 1),
        duration_minutes=duration if isinstance(duration, int) else None,
        segments=tuple(
            CashSegment(
                airline=s.get("airline", ""),
                flight_number=str(s.get("flight_number", "")),
                origin=s.get("origin", ""),
                destination=s.get("destination", ""),
                departs_at=s.get("departure_local"),
                arrives_at=s.get("arrival_local"),
                cabin=s.get("cabin_class"),
            )
            for s in segments
        ),
        cabin_matches=raw.get("cabin_matches_request") is not False,
    )


def _decimal(raw) -> Decimal | None:
    if isinstance(raw, bool) or raw is None:
        return None
    try:
        value = Decimal(str(raw))
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def _train_prompt(origin: str, destination: str, hits: list[dict]) -> str:
    lines = [
        f"Estimate one adult's one-way train fare from {origin} to {destination} "
        "in US dollars, from these web search results only. Convert other "
        "currencies to USD. List the URLs you used.",
        "",
    ]
    for hit in hits:
        lines.append(f"- {hit.get('title', '')} ({hit['url']}): {hit.get('description', '')}")
    lines += [
        "",
        'Reply with JSON only: {"usd_per_seat": 95, "sources": ["https://..."]}. '
        'If the results give no fare, reply {"usd_per_seat": null, "sources": []}.',
    ]
    return "\n".join(lines)


def _read_estimate(reply: str, urls: list[str]) -> Price | None:
    """The model's estimate, if it is a positive amount backed by at least
    one of the search results. Sources the search didn't return are dropped."""
    try:
        data = json.loads(reply[reply.index("{") : reply.rindex("}") + 1])
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    usd = _decimal(data.get("usd_per_seat"))
    sources = data.get("sources")
    if usd is None or usd <= 0 or not isinstance(sources, list):
        return None
    kept = [url for url in dict.fromkeys(sources) if url in urls]
    if not kept:
        return None
    return Price(usd, kept[0], is_estimate=True, other_sources=tuple(kept[1:]))
