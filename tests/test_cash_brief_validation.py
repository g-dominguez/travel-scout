"""A Cash Brief's validation: every reason it can't be checked, at once."""

from dataclasses import replace
from datetime import date

import pytest

from travel_scout.brief import Cabin, CashPlace, Party, validate

from briefs import cash_brief


def test_the_example_cash_brief_is_valid():
    assert validate(cash_brief()) == []


def test_a_cash_brief_without_a_cash_limit_is_valid():
    assert validate(replace(cash_brief(), cash_limit_usd=None)) == []


@pytest.mark.parametrize(
    ("party", "reasons"),
    [
        (Party(adults=9), []),
        (Party(adults=2, infants_on_lap=2, infants_in_seat=2), []),
        (
            Party(adults=6, children=4),
            ["10 Travelers is more than Google allows (9 at most)"],
        ),
        (Party(adults=0, children=2), ["No adults (at least one must fly)"]),
        (
            Party(adults=1, infants_on_lap=2),
            ["2 infants on a lap for 1 adult (at most one per adult)"],
        ),
        (
            Party(adults=1, infants_in_seat=2, infants_on_lap=1),
            ["3 infants for 1 adult (at most two per adult)"],
        ),
        (Party(adults=2, children=-1), ["Children can't be negative (-1)"]),
    ],
)
def test_the_party_follows_googles_rules(party, reasons):
    assert validate(replace(cash_brief(), party=party)) == reasons


@pytest.mark.parametrize(
    ("change", "reasons"),
    [
        (
            {"arrive_by": date(2027, 5, 3)},
            ['"arrive by" (2027-05-03) is before "leave no earlier than" (2027-05-04)'],
        ),
        (
            {"arrive_by_stretch_days": -1},
            ['Stretch on "arrive by" is negative (-1 days)'],
        ),
        ({"acceptable_cabins": ()}, ["No Acceptable Cabins"]),
        (
            {"acceptable_cabins": (Cabin.ECONOMY, Cabin.ECONOMY)},
            ["economy is listed twice in Acceptable Cabins"],
        ),
        ({"cash_limit_usd": -5}, ["Cash Limit is negative (-$5)"]),
        ({"owner_id": " "}, ["No owner ID"]),
        ({"max_stops": -1}, ["Max stops is negative (-1)"]),
        (
            {"airlines": ("UA", "ONEWORLD", "United")},
            ['"United" isn\'t an airline code or alliance '
             "(ONEWORLD, SKYTEAM or STAR_ALLIANCE)"],
        ),
        (
            {"avoid_connections": ("ORD", "Chicago")},
            ['"Chicago" isn\'t an airport code (connecting airports to avoid)'],
        ),
    ],
)
def test_each_value_is_checked(change, reasons):
    assert validate(replace(cash_brief(), **change)) == reasons


@pytest.mark.parametrize(
    ("origin", "reasons"),
    [
        (CashPlace(), ["No starting point"]),
        (CashPlace(airports=("DEN", "BOULDER")), ['"BOULDER" isn\'t an airport code (starting point)']),
        (CashPlace(city_code="Denver"), ['"Denver" isn\'t a Google city code (starting point)']),
        (
            CashPlace(airports=("DEN",), city_code="/m/02cl1"),
            ["The starting point is both a city and airports; pick one"],
        ),
        (
            CashPlace(city_code="/m/04jpl", name="London, United Kingdom"),
            ["The starting point and the destination are the same"],
        ),
    ],
)
def test_each_end_is_an_airport_list_or_one_city(origin, reasons):
    assert validate(replace(cash_brief(), origin=origin)) == reasons


def test_every_problem_is_reported_at_once():
    brief = replace(
        cash_brief(),
        arrive_by=date(2027, 5, 1),
        acceptable_cabins=(),
        party=Party(adults=0, children=1),
    )

    assert validate(brief) == [
        '"arrive by" (2027-05-01) is before "leave no earlier than" (2027-05-04)',
        "No adults (at least one must fly)",
        "No Acceptable Cabins",
    ]
