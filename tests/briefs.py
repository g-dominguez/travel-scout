"""Example Briefs for tests. Names and values are made up."""

from datetime import date

from travel_scout.brief import (
    Brief,
    BookingGroup,
    Cabin,
    CardProgram,
    CashBrief,
    CashLimit,
    CashPlace,
    Party,
    PointsLimit,
    Reach,
)

PE, Y, J = Cabin.PREMIUM_ECONOMY, Cabin.ECONOMY, Cabin.BUSINESS


def europe_brief() -> Brief:
    """Six Travelers, Nice to LAX, three couples with mixed Acceptable Cabins."""
    return Brief(
        owner_id="planner-1",
        booking_groups=(
            BookingGroup(
                travelers=("Ana", "Ben"),
                card_programs=frozenset({CardProgram.CHASE, CardProgram.AMEX}),
                acceptable_cabins=(PE, Y),
            ),
            BookingGroup(
                travelers=("Cleo", "Dev"),
                card_programs=frozenset({CardProgram.CAPITAL_ONE}),
                acceptable_cabins=(PE,),
            ),
            BookingGroup(
                travelers=("Eli", "Fay"),
                card_programs=frozenset({CardProgram.AMEX}),
                acceptable_cabins=(Y,),
            ),
        ),
        origin="NCE",
        leave_no_earlier_than=date(2027, 7, 17),
        destination="LAX",
        arrive_by=date(2027, 7, 19),
        points_limits={
            PE: PointsLimit(60_000, stretch=10_000),
            Y: PointsLimit(35_000),
        },
        cash_limit=CashLimit(usd=2_500, stretch_usd=300),
        origin_reach=Reach(
            "European hubs reachable from Nice",
            airports=frozenset({"CDG", "FCO", "MXP"}),
        ),
        destination_reach=Reach(
            "US hubs with a same-day connection to LAX",
            airports=frozenset({"JFK", "EWR", "SFO"}),
        ),
        preferences=("no red-eyes",),
    )


def solo_brief() -> Brief:
    """One Traveler in business, Boston to Tokyo, no Reach or Stretch."""
    return Brief(
        owner_id="planner-1",
        booking_groups=(
            BookingGroup(
                travelers=("Gus",),
                card_programs=frozenset({CardProgram.CHASE}),
                acceptable_cabins=(J,),
            ),
        ),
        origin="BOS",
        leave_no_earlier_than=date(2027, 3, 2),
        destination="HND",
        arrive_by=date(2027, 3, 4),
        points_limits={J: PointsLimit(90_000)},
        cash_limit=CashLimit(usd=400),
    )


def cash_brief() -> CashBrief:
    """Two adults and a child on cash fares, Denver to any London airport,
    economy or premium economy, a three-day window."""
    return CashBrief(
        owner_id="planner-1",
        origin=CashPlace(airports=("DEN",)),
        destination=CashPlace(
            city_code="/m/04jpl",
            name="London, United Kingdom",
            city_airports=("LHR", "LGW"),
        ),
        leave_no_earlier_than=date(2027, 5, 4),
        arrive_by=date(2027, 5, 6),
        party=Party(adults=2, children=1),
        acceptable_cabins=(Y, PE),
        cash_limit_usd=2_400,
        preferences=("morning departures",),
    )
