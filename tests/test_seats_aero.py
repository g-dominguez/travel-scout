"""The seats.aero award source, tested against recorded-shape responses with
made-up data. No test reaches the network: each one hands the source a fake
`urlopen` that answers from a fixture or raises the failure under test."""

import io
import json
import urllib.error
import urllib.parse
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from travel_scout.brief import Cabin
from travel_scout.ports import AwardSearch, AwardSourceError, Money
from travel_scout.seats_aero import SeatsAeroAwardSource

FIXTURES = Path(__file__).parent / "fixtures" / "seats_aero"
MADE_UP_KEY = "made-up-key-0123456789"

PE, Y, J = Cabin.PREMIUM_ECONOMY, Cabin.ECONOMY, Cabin.BUSINESS


def bos_hnd(*cabins: Cabin) -> AwardSearch:
    return AwardSearch(
        origins="BOS",
        destinations="HND",
        first_date=date(2027, 3, 1),
        last_date=date(2027, 3, 7),
        cabins=frozenset(cabins),
    )


class FakeUrlopen:
    """Stands in for urllib.request.urlopen. Answers with `body`, or raises
    `error`. Keeps every request so tests can check what was sent."""

    def __init__(self, body: bytes | None = None, error: Exception | None = None):
        self.body = body
        self.error = error
        self.requests = []

    def __call__(self, request, timeout):
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        return io.BytesIO(self.body)


def answering(data) -> FakeUrlopen:
    return FakeUrlopen(json.dumps(data).encode())


def fixture(name: str) -> FakeUrlopen:
    return FakeUrlopen((FIXTURES / name).read_bytes())


def source(urlopen: FakeUrlopen, key: str | None = MADE_UP_KEY) -> SeatsAeroAwardSource:
    return SeatsAeroAwardSource(api_key=lambda: key, urlopen=urlopen)


def sent_params(urlopen: FakeUrlopen) -> dict[str, str]:
    [request] = urlopen.requests
    query = urllib.parse.urlsplit(request.full_url).query
    return dict(urllib.parse.parse_qsl(query))


# --- Seats found ------------------------------------------------------------


def test_finds_seats_in_every_requested_cabin_and_no_other():
    seats = source(fixture("bos_hnd_several_cabins.json")).search(bos_hnd(PE, J))

    assert sorted((s.program, s.departs_on, s.cabin.value) for s in seats) == [
        ("aeroplan", date(2027, 3, 3), "business"),
        ("aeroplan", date(2027, 3, 3), "premium economy"),
        ("flyingblue", date(2027, 3, 4), "business"),
    ]


def test_a_flight_is_read_with_its_details():
    seats = source(fixture("bos_hnd_several_cabins.json")).search(bos_hnd(J))

    [connecting] = [s for s in seats if s.program == "aeroplan"]
    assert connecting.origin == "BOS"
    assert connecting.destination == "HND"
    assert connecting.points_per_seat == 85_000
    assert connecting.taxes_per_seat == Money(Decimal("70.20"), "USD")
    assert connecting.seats_left == 4
    assert connecting.departs_at == "2027-03-03T07:40:00"  # local time, no "Z"
    assert connecting.arrives_at == "2027-03-04T16:15:00"  # local time at HND
    assert connecting.airlines == "ZZ, QQ"
    assert connecting.flight_numbers == "ZZ 210, QQ 7"
    assert connecting.stops == 1
    assert connecting.connections == ("YYZ",)
    assert connecting.mixed_cabin_pct == 12
    assert connecting.last_seen == datetime(2027, 1, 29, 21, tzinfo=timezone.utc)
    assert connecting.booking_link.startswith("https://seats.aero/")


def test_a_program_without_flight_details_counts_as_one_flight():
    seats = source(fixture("bos_hnd_several_cabins.json")).search(bos_hnd(J))

    [summary_only] = [s for s in seats if s.program == "flyingblue"]
    assert summary_only.points_per_seat == 90_000  # sent as the string "90000"
    assert summary_only.seats_left is None  # 0 means seats.aero doesn't know
    assert summary_only.taxes_per_seat == Money(Decimal("210.50"), "EUR")


def test_taxes_without_an_amount_or_currency_are_unknown():
    seats = source(fixture("bos_hnd_several_cabins.json")).search(bos_hnd(Y))

    [united] = [s for s in seats if s.program == "united"]
    assert united.taxes_per_seat is None


def test_a_flight_with_no_points_price_is_left_out():
    seats = source(fixture("bos_hnd_several_cabins.json")).search(bos_hnd(J))

    assert all(s.flight_numbers != "ZZ 300" for s in seats)


def test_every_seat_is_returned_with_no_result_cap():
    items = [
        {
            "Date": f"2027-03-{day:02d}",
            "Source": "aeroplan",
            "Route": {"OriginAirport": "BOS", "DestinationAirport": "HND"},
            "WAvailable": True,
            "WMileageCost": str(60_000 + day),
            "WRemainingSeats": 1,
            "AvailabilityTrips": [],
        }
        for day in range(1, 29)
    ]
    seats = source(answering({"data": items, "hasMore": False})).search(bos_hnd(PE))

    assert len(seats) == 28


def test_seats_come_back_cheapest_first():
    seats = source(fixture("bos_hnd_several_cabins.json")).search(bos_hnd(PE, J))

    points = [s.points_per_seat for s in seats]
    assert points == sorted(points)


# --- Nothing found ----------------------------------------------------------


def test_no_seats_is_an_empty_list_not_a_failure():
    assert source(fixture("empty.json")).search(bos_hnd(PE)) == []


def test_seats_only_in_other_cabins_is_an_empty_list():
    assert source(fixture("bos_hnd_several_cabins.json")).search(bos_hnd(Cabin.FIRST)) == []


# --- What is sent -----------------------------------------------------------


def test_searches_seats_aeros_cached_data_only():
    urlopen = fixture("empty.json")
    source(urlopen).search(bos_hnd(PE))

    [request] = urlopen.requests
    assert request.get_method() == "GET"
    assert request.full_url.startswith("https://seats.aero/partnerapi/search?")


def test_sends_the_route_dates_and_flight_details_request():
    urlopen = fixture("empty.json")
    source(urlopen).search(bos_hnd(PE))

    params = sent_params(urlopen)
    assert params["origin_airport"] == "BOS"
    assert params["destination_airport"] == "HND"
    assert params["start_date"] == "2027-03-01"
    assert params["end_date"] == "2027-03-07"
    assert params["include_trips"] == "true"
    assert params["min_cabin_pct"] == "0"  # so Mixed Cabin flights come back, labeled
    assert params["take"] == "1000"


def test_one_search_sends_several_origins_and_destinations_comma_separated():
    # https://developers.seats.aero/reference/cached-search: origin_airport and
    # destination_airport are "Comma-delimited if multiple, such as SFO,LAX".
    urlopen = fixture("empty.json")
    search = replace(
        bos_hnd(J),
        origins=frozenset({"JFK", "BOS"}),
        destinations=frozenset({"NRT", "HND"}),
    )
    source(urlopen).search(search)

    params = sent_params(urlopen)
    assert params["origin_airport"] == "BOS,JFK"
    assert params["destination_airport"] == "HND,NRT"


def test_seats_on_every_route_of_a_several_airport_search_come_back():
    items = [
        {
            "Date": "2027-03-02",
            "Source": "aeroplan",
            "Route": {"OriginAirport": origin, "DestinationAirport": destination},
            "JAvailable": True,
            "JMileageCost": "85000",
            "JRemainingSeats": 2,
        }
        for origin, destination in [("BOS", "HND"), ("JFK", "NRT")]
    ]
    search = replace(
        bos_hnd(J), origins=frozenset({"BOS", "JFK"}), destinations=frozenset({"HND", "NRT"})
    )

    seats = source(answering({"data": items, "hasMore": False})).search(search)

    assert sorted((s.origin, s.destination) for s in seats) == [
        ("BOS", "HND"),
        ("JFK", "NRT"),
    ]


def test_more_results_than_one_page_holds_is_logged_without_content(caplog):
    # Only the first 1,000 results come back; paging would spend more calls.
    with caplog.at_level("WARNING"):
        source(answering({"data": [], "hasMore": True})).search(bos_hnd(J))

    assert [r.getMessage() for r in caplog.records] == [
        "seats.aero had more results than one call returns (take=1000); "
        "the rest were left out"
    ]


def test_one_cabin_is_sent_as_seats_aeros_cabin_name():
    urlopen = fixture("empty.json")
    source(urlopen).search(bos_hnd(PE))

    assert sent_params(urlopen)["cabins"] == "premium"


def test_several_cabins_are_filtered_here_not_by_seats_aero():
    # seats.aero says results "must have these cabins", which may mean all of them
    urlopen = fixture("empty.json")
    source(urlopen).search(bos_hnd(PE, Y))

    assert "cabins" not in sent_params(urlopen)


def test_programs_are_sent_as_seats_aeros_sources():
    urlopen = fixture("empty.json")
    search = replace(bos_hnd(J), programs=frozenset({"united", "aeroplan"}))
    source(urlopen).search(search)

    assert sent_params(urlopen)["sources"] == "aeroplan,united"


def test_a_search_for_every_program_sends_no_sources():
    urlopen = fixture("empty.json")
    source(urlopen).search(bos_hnd(J))

    assert "sources" not in sent_params(urlopen)


def test_a_search_with_no_cabins_is_refused_without_a_call():
    urlopen = fixture("empty.json")

    with pytest.raises(ValueError):
        source(urlopen).search(bos_hnd())
    assert urlopen.requests == []


# --- The API key ------------------------------------------------------------


def test_the_api_key_goes_in_the_header_not_the_url():
    urlopen = fixture("empty.json")
    source(urlopen).search(bos_hnd(PE))

    [request] = urlopen.requests
    assert request.get_header("Partner-authorization") == MADE_UP_KEY
    assert MADE_UP_KEY not in request.full_url


def test_the_api_key_is_read_from_the_environment_by_default(monkeypatch):
    monkeypatch.setenv("SEATS_AERO_API_KEY", MADE_UP_KEY)
    urlopen = fixture("empty.json")

    SeatsAeroAwardSource(urlopen=urlopen).search(bos_hnd(PE))

    [request] = urlopen.requests
    assert request.get_header("Partner-authorization") == MADE_UP_KEY


@pytest.mark.parametrize("key", [None, "", "   "])
def test_a_missing_api_key_fails_without_a_call(key):
    urlopen = fixture("empty.json")

    with pytest.raises(AwardSourceError, match="SEATS_AERO_API_KEY is not set"):
        source(urlopen, key=key).search(bos_hnd(PE))
    assert urlopen.requests == []


def test_the_api_key_is_not_in_the_sources_repr():
    assert MADE_UP_KEY not in repr(source(fixture("empty.json")))


# --- Failed calls -----------------------------------------------------------


def http_error(code: int) -> urllib.error.HTTPError:
    url = "https://seats.aero/partnerapi/search"
    return urllib.error.HTTPError(url, code, "error", {}, io.BytesIO(b"bad_partner_key"))


FAILURES = {
    "rejected key": (FakeUrlopen(error=http_error(401)), "rejected the API key"),
    "forbidden": (FakeUrlopen(error=http_error(403)), "rejected the API key"),
    "rate limited": (FakeUrlopen(error=http_error(429)), "rate limit"),
    "server error": (FakeUrlopen(error=http_error(500)), "HTTP 500"),
    "unreachable": (FakeUrlopen(error=urllib.error.URLError("down")), "Couldn't reach"),
    "timed out": (FakeUrlopen(error=TimeoutError()), "Couldn't reach"),
    "not JSON": (FakeUrlopen(b"<html>oops</html>"), "isn't valid JSON"),
    "not an object": (answering([1, 2]), "unexpected format"),
    "no results list": (answering({"hasMore": False}), "without a list of results"),
}


@pytest.mark.parametrize("urlopen, reason", FAILURES.values(), ids=FAILURES.keys())
def test_a_failed_call_raises_instead_of_returning_no_seats(urlopen, reason):
    with pytest.raises(AwardSourceError, match=reason) as failure:
        source(urlopen).search(bos_hnd(PE))

    assert MADE_UP_KEY not in str(failure.value)
