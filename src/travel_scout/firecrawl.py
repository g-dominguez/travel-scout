"""The Firecrawl Positioning price source (ADR 0004).

Uses Firecrawl's v2 API:

- Flights: Google Flights through Alexandria (`POST /v2/scrape` with an
  `alexandria` body, provider `flights-google-com`, capability
  `flights/search_flights`). Fares are for every Traveler together.
- Stays: Booking.com through Alexandria (provider `booking-com`, capability
  `hotels/search`), searched near the airport.
- Trains: Firecrawl web search (`POST /v2/search`). There is no rail fare
  source, so the model reads the results and gives an estimate in USD,
  which is marked as one and keeps the links it came from.

Every call's credits are added to `credits_used` and passed to `on_credits`,
so the spend cap can keep and count them. The API key is read on every call, never kept, and never put in a
message.
"""

import json
import logging
import math
import os
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from travel_scout.ports import Fare, Model, ModelError, PositioningPriceError, Price

logger = logging.getLogger(__name__)

API_URL = "https://api.firecrawl.dev/v2"
TIMEOUT_SECONDS = 60
SEARCH_RESULTS = 5


def api_key_from_environment() -> str | None:
    return os.getenv("FIRECRAWL_API_KEY")


class FirecrawlPositioningPrices:
    """A PositioningPrices backed by Firecrawl.

    `api_key` is called for the key on every request, so the key can come
    from the environment or from AWS. `model` reads web search results for
    train estimates.
    """

    def __init__(
        self,
        api_key: Callable[[], str | None] = api_key_from_environment,
        *,
        model: Model,
        urlopen=urllib.request.urlopen,
        on_credits: Callable[[int], None] = lambda credits: None,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._urlopen = urlopen
        self._on_credits = on_credits
        self.credits_used = 0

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
        self._spent(response.get("creditsUsed"))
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

    def _spent(self, credits) -> None:
        credits = int(credits or 0)
        self.credits_used += credits
        if credits:
            self._on_credits(credits)

    def _run(self, provider: str, capability: str, options: dict) -> dict:
        """Run one Alexandria capability and return its data."""
        response = self._post(
            "/scrape",
            {"alexandria": {"provider": provider, "capability": capability, "options": options}},
        )
        results = (response.get("data") or {}).get("alexandria")
        if not isinstance(results, list) or not results:
            raise PositioningPriceError(f"Firecrawl sent no result from {provider}.")
        [result] = results[:1]
        self._spent(result.get("creditsCost"))
        if result.get("error"):
            error = result["error"]
            code = error.get("code") if isinstance(error, dict) else error
            raise PositioningPriceError(f"{provider} failed in Firecrawl ({code}).")
        data = result.get("data")
        if not isinstance(data, dict):
            raise PositioningPriceError(f"Firecrawl sent no data from {provider}.")
        return data

    def _post(self, path: str, body: dict) -> dict:
        """POST to Firecrawl. Messages never include the key."""
        api_key = (self._api_key() or "").strip()
        if not api_key:
            raise PositioningPriceError("FIRECRAWL_API_KEY is not set.")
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
                raise PositioningPriceError(
                    f"Firecrawl rejected the API key (HTTP {e.code})."
                ) from None
            if e.code == 402:
                raise PositioningPriceError("Firecrawl is out of credits (HTTP 402).") from None
            if e.code == 429:
                raise PositioningPriceError("Firecrawl rate limit reached (HTTP 429).") from None
            raise PositioningPriceError(
                f"Firecrawl returned an error (HTTP {e.code})."
            ) from None
        except (urllib.error.URLError, TimeoutError):
            raise PositioningPriceError("Couldn't reach Firecrawl.") from None
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            raise PositioningPriceError("Firecrawl sent a response that isn't valid JSON.") from None
        if not isinstance(data, dict) or not data.get("success"):
            raise PositioningPriceError("Firecrawl said the request didn't succeed.")
        return data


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
