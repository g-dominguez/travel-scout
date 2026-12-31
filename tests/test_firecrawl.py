"""The Firecrawl Positioning price source, tested against API-shaped responses
with made-up data. No test reaches the network: each one hands the source a
fake `urlopen` that answers from a fixture or raises the failure under test."""

import io
import json
import urllib.error
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from travel_scout.fakes import FakeModel
from travel_scout.firecrawl import RETRY_WAIT_SECONDS, FirecrawlPositioningPrices
from travel_scout.ports import PositioningPriceError

FIXTURES = Path(__file__).parent / "fixtures" / "firecrawl"
MADE_UP_KEY = "fc-made-up-key-0123456789"


class FakeUrlopen:
    """Stands in for urllib.request.urlopen. Answers each request with the
    next body (raising it if it is an exception), or raises `error`. Keeps
    every request."""

    def __init__(self, *bodies: bytes | Exception, error: Exception | None = None):
        self.bodies = list(bodies)
        self.error = error
        self.requests = []

    def __call__(self, request, timeout):
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        body = self.bodies.pop(0)
        if isinstance(body, Exception):
            raise body
        return io.BytesIO(body)

    def sent(self, index=0) -> dict:
        return json.loads(self.requests[index].data)


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def answering(data) -> bytes:
    return json.dumps(data).encode()


def source(
    urlopen, key=MADE_UP_KEY, model=None, waits=None
) -> FirecrawlPositioningPrices:
    """`waits`, if given, collects each wait before a second try."""
    return FirecrawlPositioningPrices(
        api_key=lambda: key,
        model=model or FakeModel(),
        urlopen=urlopen,
        sleep=(waits if waits is not None else []).append,
    )


# --- Flights: Google Flights -------------------------------------------------


def test_flight_fares_come_from_google_flights_for_every_traveler():
    urlopen = FakeUrlopen(fixture("google_flights_jfk_lax.json"))

    fares = source(urlopen).flight_fares("JFK", "LAX", date(2027, 7, 18), travelers=6)

    request = urlopen.requests[0]
    assert request.full_url == "https://api.firecrawl.dev/v2/scrape"
    assert request.get_method() == "POST"
    assert request.get_header("Authorization") == f"Bearer {MADE_UP_KEY}"
    assert urlopen.sent() == {
        "alexandria": {
            "provider": "flights-google-com",
            "capability": "flights/search_flights",
            "options": {
                "origin": "JFK",
                "destination": "LAX",
                "departure_date": "2027-07-18",
                "adults": 6,
                "cabin_class": "economy",
                "currency": "USD",
                "limit": 20,
            },
        }
    }
    assert [(f.flight_numbers, f.price.usd, f.departs_at, f.arrives_at) for f in fares] == [
        ("ZZ401", Decimal("1200"), "2027-07-18T19:30:00", "2027-07-18T22:45:00"),
        ("QQ12, QQ88", Decimal("980"), "2027-07-18T15:00:00", "2027-07-18T21:10:00"),
    ]
    assert fares[0].price.source_url == "https://www.google.com/travel/flights?tfs=made-up"
    assert not fares[0].price.is_estimate


# --- Stays: Booking.com ------------------------------------------------------


def test_a_stay_is_the_cheapest_room_near_the_airport_with_taxes_included():
    urlopen = FakeUrlopen(fixture("booking_fco.json"))

    price = source(urlopen).stay("FCO", date(2027, 7, 17), nights=1, travelers=6)

    assert urlopen.sent()["alexandria"] == {
        "provider": "booking-com",
        "capability": "hotels/search",
        "options": {
            "query": "FCO airport",
            "checkin": "2027-07-17",
            "checkout": "2027-07-18",
            "adults": 6,
            "rooms": 3,
            "currency": "USD",
            "rows": 25,
        },
    }
    assert price.usd == Decimal("610.5")
    assert price.source_url == "https://www.booking.com/hotel/it/made-up-airport.html"


def test_no_stay_when_every_room_is_sold_out():
    body = answering({"success": True, "data": {"alexandria": [
        {"creditsCost": 5, "data": {"results": [
            {"is_sold_out": True, "price": {"amount": 1, "currency": "USD"}, "url": "u"}
        ]}}
    ]}})

    assert source(FakeUrlopen(body)).stay("FCO", date(2027, 7, 17), 1, 6) is None


# --- Trains: web search, read by the model ----------------------------------


def test_a_train_estimate_is_read_from_web_search_and_keeps_its_sources():
    urlopen = FakeUrlopen(fixture("search_trains.json"))
    model = FakeModel([json.dumps({
        "usd_per_seat": 95,
        "sources": ["https://example.test/nice-rome-trains", "https://example.test/rail-guide"],
    })])

    price = source(urlopen, model=model).train_estimate("Nice", "Rome")

    request = urlopen.requests[0]
    assert request.full_url == "https://api.firecrawl.dev/v2/search"
    assert urlopen.sent() == {
        "query": "train from Nice to Rome one-way ticket price",
        "limit": 5,
    }
    assert price.usd == Decimal("95")
    assert price.is_estimate
    assert price.sources == (
        "https://example.test/nice-rome-trains",
        "https://example.test/rail-guide",
    )
    [prompt] = model.prompts
    assert "Made-up: tickets from about 80 EUR one way." in prompt


def test_a_source_the_search_did_not_return_is_never_given():
    urlopen = FakeUrlopen(fixture("search_trains.json"))
    model = FakeModel([json.dumps({
        "usd_per_seat": 95,
        "sources": ["https://example.test/made-up-elsewhere", "https://example.test/rail-guide"],
    })])

    price = source(urlopen, model=model).train_estimate("Nice", "Rome")

    assert price.sources == ("https://example.test/rail-guide",)


@pytest.mark.parametrize("reply", [
    "about 90 dollars",
    json.dumps({"usd_per_seat": -5, "sources": ["https://example.test/rail-guide"]}),
    json.dumps({"usd_per_seat": 95, "sources": []}),
    json.dumps({"usd_per_seat": None, "sources": ["https://example.test/rail-guide"]}),
])
def test_no_train_estimate_when_the_models_reading_cannot_be_used(reply):
    urlopen = FakeUrlopen(fixture("search_trains.json"))

    price = source(urlopen, model=FakeModel([reply])).train_estimate("Nice", "Rome")

    assert price is None


def test_no_train_estimate_and_no_model_call_when_the_search_finds_nothing():
    body = answering({"success": True, "data": {"web": []}, "creditsUsed": 2})
    model = FakeModel()

    assert source(FakeUrlopen(body), model=model).train_estimate("Nice", "Rome") is None
    assert model.prompts == []


# --- Credits ------------------------------------------------------------------


def test_credits_used_are_counted_for_the_spend_cap():
    urlopen = FakeUrlopen(
        fixture("google_flights_jfk_lax.json"),
        fixture("booking_fco.json"),
        fixture("search_trains.json"),
    )
    model = FakeModel([json.dumps(
        {"usd_per_seat": 95, "sources": ["https://example.test/rail-guide"]})])
    prices = source(urlopen, model=model)

    prices.flight_fares("JFK", "LAX", date(2027, 7, 18), 6)
    prices.stay("FCO", date(2027, 7, 17), 1, 6)
    prices.train_estimate("Nice", "Rome")

    assert prices.credits_used == 5 + 5 + 2


def test_each_calls_credits_are_reported_as_they_are_spent_so_they_can_be_kept():
    urlopen = FakeUrlopen(
        fixture("google_flights_jfk_lax.json"), fixture("search_trains.json")
    )
    model = FakeModel([json.dumps(
        {"usd_per_seat": 95, "sources": ["https://example.test/rail-guide"]})])
    reported = []
    prices = FirecrawlPositioningPrices(
        api_key=lambda: MADE_UP_KEY, model=model, urlopen=urlopen,
        on_credits=reported.append,
    )

    prices.flight_fares("JFK", "LAX", date(2027, 7, 18), 6)
    prices.train_estimate("Nice", "Rome")

    assert reported == [5, 2]


# --- Failures and the key ------------------------------------------------------


def test_a_missing_key_fails_without_calling_firecrawl():
    urlopen = FakeUrlopen()

    with pytest.raises(PositioningPriceError, match="FIRECRAWL_API_KEY is not set"):
        source(urlopen, key=None).flight_fares("JFK", "LAX", date(2027, 7, 18), 6)
    assert urlopen.requests == []


@pytest.mark.parametrize("code, message", [
    (401, "rejected the API key"),
    (402, "out of credits"),
    (429, "rate limit"),
    (500, "HTTP 500"),
])
def test_an_http_error_is_a_failed_call_and_never_shows_the_key(code, message):
    error = urllib.error.HTTPError(
        "https://api.firecrawl.dev/v2/scrape", code, "made-up", {}, io.BytesIO(b"{}")
    )

    with pytest.raises(PositioningPriceError, match=message) as raised:
        source(FakeUrlopen(error=error)).flight_fares("JFK", "LAX", date(2027, 7, 18), 6)
    assert MADE_UP_KEY not in str(raised.value)


def test_an_unreachable_api_is_a_failed_call():
    error = urllib.error.URLError("made-up outage")

    with pytest.raises(PositioningPriceError, match="Couldn't reach Firecrawl"):
        source(FakeUrlopen(error=error)).stay("FCO", date(2027, 7, 17), 1, 6)


def test_a_provider_error_is_a_failed_call_not_no_fares():
    body = answering({"success": True, "data": {"alexandria": [
        {"error": {"code": "upstream_error", "message": "made-up"}}
    ]}})

    with pytest.raises(PositioningPriceError, match="upstream_error"):
        source(FakeUrlopen(body)).flight_fares("JFK", "LAX", date(2027, 7, 18), 6)


def test_an_unsuccessful_response_is_a_failed_call():
    body = answering({"success": False, "error": "made-up"})

    with pytest.raises(PositioningPriceError):
        source(FakeUrlopen(body)).train_estimate("Nice", "Rome")


def test_a_failed_model_call_is_a_failed_train_estimate_not_no_estimate(caplog):
    model = FakeModel()
    model.failing = True

    with pytest.raises(PositioningPriceError, match="model"):
        source(FakeUrlopen(fixture("search_trains.json")), model=model).train_estimate(
            "Nice", "Rome"
        )
    assert "made-up outage" in caplog.text


# --- A second try -----------------------------------------------------------

BLOCKED = answering({"success": True, "data": {"alexandria": [
    {"error": {"code": "upstream_blocked", "message": "made-up"}}
]}})


def http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        "https://api.firecrawl.dev/v2/scrape", code, "made-up", {}, io.BytesIO(b"{}")
    )


@pytest.mark.parametrize("failure", [BLOCKED, http_error(429)], ids=["blocked", "429"])
def test_a_blocked_or_rate_limited_lookup_is_tried_once_more_after_a_wait(failure):
    urlopen = FakeUrlopen(failure, fixture("google_flights_jfk_lax.json"))
    waits = []

    fares = source(urlopen, waits=waits).flight_fares("JFK", "LAX", date(2027, 7, 18), 6)

    assert fares
    assert len(urlopen.requests) == 2
    assert urlopen.sent(1) == urlopen.sent(0)
    assert waits == [RETRY_WAIT_SECONDS]


def test_a_lookup_blocked_twice_is_a_failed_call():
    urlopen = FakeUrlopen(BLOCKED, BLOCKED)

    with pytest.raises(PositioningPriceError, match="upstream_blocked"):
        source(urlopen).stay("FCO", date(2027, 7, 17), 1, 6)
    assert len(urlopen.requests) == 2


@pytest.mark.parametrize("failure", [
    http_error(500),
    http_error(402),
    answering({"success": True, "data": {"alexandria": [
        {"error": {"code": "upstream_error", "message": "made-up"}}
    ]}}),
], ids=["500", "out of credits", "provider error"])
def test_other_failures_are_not_tried_again(failure):
    urlopen = FakeUrlopen(failure)
    waits = []

    with pytest.raises(PositioningPriceError):
        source(urlopen, waits=waits).flight_fares("JFK", "LAX", date(2027, 7, 18), 6)
    assert len(urlopen.requests) == 1
    assert waits == []
