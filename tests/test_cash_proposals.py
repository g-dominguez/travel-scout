"""Tests at the Cash Proposals seam: a Cash Brief, its kept cash results and
its cash search tries in; each day's Proposals per cabin and the Cheapest
pick out. Flights, prices and places are made up."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from briefs import cash_brief
from travel_scout.brief import Cabin
from travel_scout.cash_proposals import cash_proposals
from travel_scout.ports import (
    CashFareResult,
    CashFlight,
    CashResult,
    CashSearch,
    CashSearchRecord,
    CashSegment,
)

Y, PE = Cabin.ECONOMY, Cabin.PREMIUM_ECONOMY
CITY = "/m/04jpl"  # the Brief's destination, a city code
DAY_1, DAY_2 = date(2027, 5, 4), date(2027, 5, 5)
TODAY = date(2027, 5, 1)
SEEN = datetime(2027, 5, 1, 6, 0, tzinfo=UTC)

BRIEF = cash_brief()  # DEN to London, 2 adults and a child, economy then PE, $2,400 limit


def flight(
    price: int,
    minutes: int,
    number: str,
    *,
    stops: int = 1,
    currency: str = "USD",
    matches: bool = True,
) -> CashFlight:
    return CashFlight(
        price=Decimal(price),
        currency=currency,
        stops=stops,
        duration_minutes=minutes,
        segments=(
            CashSegment("XX", number, "DEN", "LHR", "2027-05-04T09:00:00", "2027-05-05T07:00:00", "economy"),
        ),
        cabin_matches=matches,
    )


def result(
    *flights: CashFlight,
    on: date = DAY_1,
    cabin: Cabin = Y,
    seen: datetime = SEEN,
    level: str | None = "typical",
) -> CashResult:
    return CashResult(
        search=CashSearch("DEN", CITY, on, cabin),
        seen_at=seen,
        result=CashFareResult(
            flights=flights,
            price_level=level,
            lowest_price=None,
            search_url=f"https://flights.example/{on}/{cabin.name}",
            credits=5,
        ),
    )


def kept(proposals, on: date = DAY_1, cabin: Cabin = Y):
    day = next(d for d in proposals.days if d.day == on)
    return next(c for c in day.cabins if c.cabin == cabin).proposals


def numbers(proposals) -> list[str]:
    return [p.segments[0].flight_number for p in proposals]


def test_keeps_the_five_cheapest_dropping_any_dearer_and_slower_than_a_kept_one():
    found = result(
        flight(1_000, 950, "A1"),
        flight(1_050, 900, "B2"),  # cheaper than C3 but slower: kept
        flight(1_100, 500, "C3"),
        flight(1_150, 700, "D4"),  # dearer and slower than C3: dropped
        flight(1_200, 450, "E5"),
        flight(1_300, 400, "F6"),
        flight(1_400, 350, "G7"),  # the sixth kept, over five
        flight(1_500, 300, "H8"),
    )

    proposals = cash_proposals(BRIEF, [found], [], TODAY)

    assert numbers(kept(proposals)) == ["A1", "B2", "C3", "E5", "F6"]


def test_shows_the_latest_search_with_the_lowest_price_seen_for_its_date_and_cabin():
    may_2, may_3 = SEEN + timedelta(days=1), SEEN + timedelta(days=2)
    searches = [
        result(flight(900, 600, "A1"), seen=SEEN),
        result(flight(850, 600, "A1"), flight(700, 600, "Z9", matches=False), seen=may_2),
        result(flight(700, 600, "P1"), cabin=PE, seen=may_2),  # another cabin
        result(flight(1_000, 600, "A1"), flight(1_100, 500, "B2"), seen=may_3),
    ]

    proposals = kept(cash_proposals(BRIEF, searches, [], TODAY))

    assert numbers(proposals) == ["A1", "B2"]
    assert [p.price for p in proposals] == [Decimal(1_000), Decimal(1_100)]
    assert {(p.lowest_seen.price, p.lowest_seen.on) for p in proposals} == {
        (Decimal(850), date(2027, 5, 2))
    }


def test_flags_a_fare_over_the_cash_limit_but_keeps_it_and_gives_the_price_per_person():
    found = result(flight(2_400, 600, "A1"), flight(2_500, 500, "B2"))

    proposals = kept(cash_proposals(BRIEF, [found], [], TODAY))

    assert [(p.price, p.over_cash_limit) for p in proposals] == [
        (Decimal(2_400), False),  # at the $2,400 limit
        (Decimal(2_500), True),
    ]
    assert [p.per_person for p in proposals] == [Decimal("800.00"), Decimal("833.33")]


def test_marks_a_result_as_of_its_day_when_a_newer_try_of_its_search_failed():
    later = SEEN + timedelta(days=1)
    searches = [
        result(flight(1_000, 600, "A1"), on=DAY_1),
        result(flight(1_000, 600, "B2"), on=DAY_2),
    ]
    tries = [
        CashSearchRecord("brief-1", CashSearch("DEN", CITY, DAY_1, Y), later, "blocked"),
        CashSearchRecord("brief-1", CashSearch("DEN", CITY, DAY_2, Y), SEEN - timedelta(hours=1), "blocked"),
    ]

    proposals = cash_proposals(BRIEF, searches, tries, TODAY)

    assert [p.as_of for p in kept(proposals, DAY_1)] == [date(2027, 5, 1)]
    assert [p.as_of for p in kept(proposals, DAY_2)] == [None]  # failed before it was seen


def picked(proposals) -> str:
    pick = proposals.cheapest
    p = next(
        p
        for day in proposals.days
        for cabin in day.cabins
        for p in cabin.proposals
        if p.proposal_id == pick.proposal_id
    )
    return p.segments[0].flight_number


def test_cheapest_is_the_lowest_first_cabin_price_then_fewer_stops_then_shorter():
    searches = [
        result(
            flight(1_000, 600, "A1", stops=1),
            flight(1_000, 700, "B2", stops=0),
            flight(1_000, 650, "C3", stops=0),
            on=DAY_1,
        ),
        result(flight(1_100, 500, "D4"), on=DAY_2),
        result(flight(900, 500, "P1"), on=DAY_1, cabin=PE),  # not the first cabin
    ]

    proposals = cash_proposals(BRIEF, searches, [], TODAY)

    assert picked(proposals) == "C3"
    assert proposals.cheapest.cabin is None  # in the first-choice cabin


def test_without_a_first_cabin_fare_cheapest_comes_from_any_cabin_and_names_it():
    searches = [
        result(flight(800, 600, "Z9", matches=False), on=DAY_1, cabin=Y),  # Google's other cabin
        result(flight(1_500, 600, "P1"), flight(1_400, 700, "P2"), on=DAY_1, cabin=PE),
    ]

    proposals = cash_proposals(BRIEF, searches, [], TODAY)

    assert picked(proposals) == "Z9"
    assert proposals.cheapest.cabin == "economy"  # the cabin its segments fly


def test_a_price_in_another_currency_is_never_picked():
    searches = [result(flight(700, 600, "E1", currency="EUR"), flight(1_000, 600, "A1"))]

    proposals = cash_proposals(BRIEF, searches, [], TODAY)

    assert picked(proposals) == "A1"
    assert cash_proposals(BRIEF, [result(flight(700, 600, "E1", currency="EUR"))], [], TODAY).cheapest is None


def test_past_dates_and_searches_the_brief_no_longer_makes_drop_out():
    economy_only = replace(BRIEF, acceptable_cabins=(Y,))
    searches = [
        result(flight(900, 600, "A1"), on=DAY_1),
        result(flight(1_000, 600, "B2"), on=DAY_2),
        result(flight(800, 600, "P1"), on=DAY_2, cabin=PE),  # a cabin since dropped
    ]

    proposals = cash_proposals(economy_only, searches, [], today=DAY_2)

    assert [d.day for d in proposals.days] == [DAY_2]
    assert [c.cabin for c in proposals.days[0].cabins] == [Y]
