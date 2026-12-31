"""The Firecrawl cash fare source for Cash Briefs, tested against API-shaped
responses with made-up data (fake airlines and airports). No test reaches the
network: each hands the source a fake `urlopen`."""

import io
import urllib.error
from datetime import date
from decimal import Decimal

import pytest
from test_firecrawl import MADE_UP_KEY, FakeUrlopen, answering, fixture

from travel_scout.firecrawl import FirecrawlCashFares
from travel_scout.ports import CashFareError, CashSegment, Party

MAY_4 = date(2027, 5, 4)


def source(urlopen, key=MADE_UP_KEY, on_credits=lambda credits: None) -> FirecrawlCashFares:
    return FirecrawlCashFares(api_key=lambda: key, urlopen=urlopen, on_credits=on_credits)


def test_a_one_way_search_asks_google_flights_for_the_whole_party_and_filters():
    urlopen = FakeUrlopen(fixture("google_flights_cash_pe.json"))

    source(urlopen).search(
        "AAA",
        "/m/0made_up",
        MAY_4,
        "premium_economy",
        Party(adults=2, children=1, infants_in_seat=1, infants_on_lap=1),
        max_stops=1,
        airlines=("ZZ", "ONEWORLD"),
        avoid_connections=("CCC",),
    )

    assert urlopen.sent() == {
        "alexandria": {
            "provider": "flights-google-com",
            "capability": "flights/search_flights",
            "options": {
                "origin": "AAA",
                "destination": "/m/0made_up",
                "departure_date": "2027-05-04",
                "cabin_class": "premium_economy",
                "adults": 2,
                "children": 1,
                "infants_in_seat": 1,
                "infants_on_lap": 1,
                "currency": "USD",
                "limit": 50,
                "max_stops": 1,
                "airlines": ["ZZ", "ONEWORLD"],
                "connecting_airports": {"exclude": ["CCC"]},
            },
        }
    }


def test_filters_left_out_are_not_sent():
    urlopen = FakeUrlopen(fixture("google_flights_cash_pe.json"))

    source(urlopen).search("AAA", "BBB", MAY_4, "economy", Party(adults=1))

    options = urlopen.sent()["alexandria"]["options"]
    assert "max_stops" not in options
    assert "airlines" not in options
    assert "connecting_airports" not in options


def test_the_result_has_each_flight_googles_price_insights_the_link_and_credits():
    result = source(FakeUrlopen(fixture("google_flights_cash_pe.json"))).search(
        "AAA", "BBB", MAY_4, "premium_economy", Party(adults=2)
    )

    nonstop, cheaper_mixed, in_euros = result.flights
    assert nonstop.price == Decimal(1450)
    assert nonstop.currency == "USD"
    assert nonstop.stops == 0
    assert nonstop.duration_minutes == 400
    assert nonstop.cabin_matches is True
    assert nonstop.segments == (
        CashSegment(
            airline="ZZ",
            flight_number="100",
            origin="AAA",
            destination="BBB",
            departs_at="2027-05-04T09:00:00",
            arrives_at="2027-05-04T15:40:00",
            cabin="premium_economy",
        ),
    )
    # No premium economy on the first leg, so Google lists a mixed itinerary.
    assert cheaper_mixed.cabin_matches is False
    assert [s.cabin for s in cheaper_mixed.segments] == ["economy", "premium_economy"]
    assert [s.flight_number for s in cheaper_mixed.segments] == ["7", "88"]
    # Kept in the currency Google gave, never relabelled as dollars.
    assert (in_euros.price, in_euros.currency) == (Decimal(1300), "EUR")
    assert result.price_level == "high"
    assert result.lowest_price == Decimal(1200)
    assert result.search_url == "https://www.google.com/travel/flights?tfs=made-up-cash"
    assert result.credits == 5


def test_without_googles_price_insights_the_level_and_lowest_price_are_unknown():
    body = answering({"success": True, "data": {"alexandria": [{
        "creditsCost": 5,
        "data": {"flights": [], "price_insights": None, "search_url": "https://example.test/s"},
    }]}})

    result = source(FakeUrlopen(body)).search("AAA", "BBB", MAY_4, "economy", Party(adults=1))

    assert result.flights == ()
    assert result.price_level is None
    assert result.lowest_price is None


# --- Failures, credits and the key ---------------------------------------------


def http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        "https://api.firecrawl.dev/v2/scrape", code, "made-up", {}, io.BytesIO(b"{}")
    )


def provider_error(code: str, credits: int | None = None) -> bytes:
    result = {"error": {"code": code, "message": "made-up"}}
    if credits is not None:
        result["creditsCost"] = credits
    return answering({"success": True, "data": {"alexandria": [result]}})


@pytest.mark.parametrize("urlopen, kind", [
    (FakeUrlopen(error=http_error(429)), CashFareError.RATE_LIMITED),
    (FakeUrlopen(provider_error("upstream_blocked")), CashFareError.BLOCKED),
    (FakeUrlopen(error=http_error(402)), CashFareError.OUT_OF_CREDITS),
    (FakeUrlopen(error=http_error(500)), CashFareError.OTHER),
    (FakeUrlopen(error=http_error(401)), CashFareError.OTHER),
    (FakeUrlopen(error=TimeoutError()), CashFareError.OTHER),
    (FakeUrlopen(provider_error("upstream_error")), CashFareError.OTHER),
    (FakeUrlopen(answering({"success": False})), CashFareError.OTHER),
], ids=["429", "blocked", "402", "500", "401", "timeout", "provider", "unsuccessful"])
def test_each_failure_says_which_kind_and_never_shows_the_key(urlopen, kind):
    with pytest.raises(CashFareError) as raised:
        source(urlopen).search("AAA", "BBB", MAY_4, "economy", Party(adults=1))

    assert raised.value.kind == kind
    assert MADE_UP_KEY not in str(raised.value)
    assert MADE_UP_KEY not in repr(raised.value)


def test_a_missing_key_fails_without_calling_firecrawl():
    urlopen = FakeUrlopen()

    with pytest.raises(CashFareError, match="FIRECRAWL_API_KEY is not set"):
        source(urlopen, key=None).search("AAA", "BBB", MAY_4, "economy", Party(adults=1))
    assert urlopen.requests == []


def test_credits_a_failed_search_reports_are_still_counted():
    reported = []
    urlopen = FakeUrlopen(
        provider_error("upstream_blocked", credits=5),
        fixture("google_flights_cash_pe.json"),
    )
    fares = source(urlopen, on_credits=reported.append)

    with pytest.raises(CashFareError):
        fares.search("AAA", "BBB", MAY_4, "economy", Party(adults=1))
    fares.search("AAA", "BBB", MAY_4, "economy", Party(adults=1))

    assert reported == [5, 5]
