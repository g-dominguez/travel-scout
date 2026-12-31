"""The Firecrawl place lookup that turns a city name into a Google city
code, tested against API-shaped responses with made-up places. No test
reaches the network."""

import pytest
from test_firecrawl import MADE_UP_KEY, FakeUrlopen, answering

from travel_scout.firecrawl import FirecrawlPlaces
from travel_scout.ports import PlaceLookupError, PlaceSuggestion


def places_answer(places, credits=1) -> bytes:
    return answering({"success": True, "data": {"alexandria": [{
        "provider": "flights-google-com",
        "capability": "flights/suggest_places",
        "creditsCost": credits,
        "data": {"count": len(places), "query": "Madeupville", "places": places},
    }]}})


def test_a_name_comes_back_as_googles_cities_and_airports_in_order():
    urlopen = FakeUrlopen(places_answer([
        {"city": "Madeupville", "id": "/m/0made_up", "kind": "city", "name": "Madeupville, Nowhere"},
        {"city": "Madeupville", "id": "AAA", "kind": "airport", "name": "Madeupville Intl"},
        {"city": "Other", "id": "BBB", "kind": "airport"},
        {"id": "", "kind": "airport", "name": "no id"},
        "not a place",
    ]))
    spent = []

    found = FirecrawlPlaces(
        api_key=lambda: MADE_UP_KEY, urlopen=urlopen, on_credits=spent.append
    ).suggest("Madeupville")

    assert urlopen.sent() == {
        "alexandria": {
            "provider": "flights-google-com",
            "capability": "flights/suggest_places",
            "options": {"query": "Madeupville"},
        }
    }
    assert found == [
        PlaceSuggestion("/m/0made_up", "city", "Madeupville, Nowhere", "Madeupville"),
        PlaceSuggestion("AAA", "airport", "Madeupville Intl", "Madeupville"),
        PlaceSuggestion("BBB", "airport", "BBB", "Other"),
    ]
    assert spent == [1]


@pytest.mark.parametrize(
    "urlopen",
    [
        FakeUrlopen(answering({"success": False})),
        FakeUrlopen(answering({"success": True, "data": {"alexandria": [
            {"creditsCost": 1, "error": {"code": "upstream_blocked"}}
        ]}})),
    ],
)
def test_a_failed_lookup_raises_and_never_shows_the_key(urlopen):
    with pytest.raises(PlaceLookupError) as raised:
        FirecrawlPlaces(api_key=lambda: MADE_UP_KEY, urlopen=urlopen).suggest("X")

    assert MADE_UP_KEY not in str(raised.value)
