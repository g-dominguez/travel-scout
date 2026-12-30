"""Tests at the picks seam: a Brief's Proposals, the Brief and the time the
Planner looks in; the Fewest points and Least cash picks and the trade
between them out. Airports, programs and prices are made up."""

from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal

from travel_scout.brief import Brief, BookingGroup, Cabin, CardProgram, PointsLimit
from travel_scout.money import Money
from travel_scout.proposal import (
    GroupChoice,
    PartKind,
    PositioningPart,
    Proposal,
    proposal_id,
)
from travel_scout.proposal_picks import Trade, picks
from travel_scout.transfer_partners import TransferPartner

CHASE = CardProgram.CHASE
PE, Y = Cabin.PREMIUM_ECONOMY, Cabin.ECONOMY
NOW = datetime(2027, 3, 10, 12, 0, tzinfo=UTC)
DAY = date(2027, 5, 1)


def usd(amount: str) -> Money:
    return Money(Decimal(amount), "USD")


def group(*travelers: str, cabins=(PE, Y)) -> BookingGroup:
    return BookingGroup(tuple(travelers), frozenset({CHASE}), cabins)


ANA_BEN = group("Ana", "Ben")


def brief(*groups: BookingGroup) -> Brief:
    groups = groups or (ANA_BEN,)
    return Brief(
        owner_id="planner",
        booking_groups=groups,
        origin="AAA",
        leave_no_earlier_than=DAY,
        destination="ZZZ",
        arrive_by=date(2027, 5, 3),
        points_limits={PE: PointsLimit(80_000), Y: PointsLimit(50_000)},
        cash_limit=None,
    )


def award(program="skyhop", points=40_000, taxes="50", cabin=PE, who=ANA_BEN) -> GroupChoice:
    """One Booking Group's seats, every card 1:1."""
    return GroupChoice(
        booking_group=who.label,
        cabin=cabin,
        program=program,
        points_per_seat=points,
        taxes_per_seat=usd(taxes) if taxes is not None else None,
        seats=len(who.travelers),
        transfers=(TransferPartner(CHASE, program, 1, 1),),
        last_seen=NOW,
    )


def proposal(*choices, origin="AAA", flights="XX100", stops=0, positioning=()) -> Proposal:
    return Proposal(
        origin=origin,
        destination="ZZZ",
        departs_on=DAY,
        flight_numbers=flights,
        stops=stops,
        choices=choices or (award(),),
        positioning=positioning,
    )


def hub_and_onward() -> Proposal:
    """Cash flight to the hub the day before, a night there, a first-choice
    award to a city that isn't the destination, then an economy award on."""
    return proposal(
        award(program="skyhop", points=30_000, taxes="200"),
        origin="HUB",
        flights="SH200",
        positioning=(
            PositioningPart(PartKind.FLIGHT, "AAA", "HUB", date(2027, 4, 30), usd("300")),
            PositioningPart(PartKind.STAY, "HUB", "HUB", date(2027, 4, 30), usd("180"), nights=1),
            PositioningPart(
                PartKind.FLIGHT,
                "MID",
                "ZZZ",
                DAY,
                usd("12"),
                labels=("award",),
                choices=(award(program="bluejet", points=10_000, taxes="6", cabin=Y),),
            ),
        ),
    )


def direct() -> Proposal:
    return proposal(award(program="oceanair", points=60_000, taxes="50"), flights="OA1")


def test_the_hub_route_is_fewest_points_and_the_direct_flight_least_cash():
    # Hub route: (30,000 + 10,000) x 2 = 80,000 points;
    #   cash 200 x 2 taxes + 300 flight + 12 award leg = $712 (the stay is left out).
    # Direct: 60,000 x 2 = 120,000 points; cash 50 x 2 = $100.
    hub, nonstop = hub_and_onward(), direct()

    result = picks([nonstop, hub], brief(), NOW)

    assert result.fewest_points.proposal_id == proposal_id(hub)
    assert result.least_cash.proposal_id == proposal_id(nonstop)
    assert result.trade == Trade(more_points=40_000, saves_usd=Decimal("612"))


def test_when_one_proposal_wins_both_it_is_the_only_pick_and_there_is_no_trade():
    cheap = proposal(award(points=20_000, taxes="10"), flights="XX1")
    dear = proposal(award(points=50_000, taxes="90"), flights="XX2")

    result = picks([dear, cheap], brief(), NOW)

    assert result.fewest_points.proposal_id == proposal_id(cheap)
    assert result.least_cash is None
    assert result.trade is None


def test_a_cheaper_second_choice_cabin_is_not_picked_while_a_first_choice_one_exists():
    economy = proposal(award(points=15_000, taxes="5", cabin=Y), flights="XX1")
    premium = proposal(award(points=45_000, taxes="80", cabin=PE), flights="XX2")

    result = picks([economy, premium], brief(), NOW)

    assert result.fewest_points.proposal_id == proposal_id(premium)
    assert result.least_cash is None
    assert result.fewest_points.cabins is None


def test_with_no_first_choice_proposal_picks_come_from_all_and_say_their_cabins():
    fewer_points = proposal(award(points=15_000, taxes="90", cabin=Y), flights="XX1")
    less_cash = proposal(award(points=25_000, taxes="5", cabin=Y), flights="XX2")

    result = picks([fewer_points, less_cash], brief(), NOW)

    assert result.fewest_points.proposal_id == proposal_id(fewer_points)
    assert result.fewest_points.cabins == "Ana & Ben: economy"
    assert result.least_cash.proposal_id == proposal_id(less_cash)
    assert result.least_cash.cabins == "Ana & Ben: economy"


def test_each_booking_group_is_held_to_its_own_first_choice():
    cy = group("Cy", cabins=(Y,))
    both_first = proposal(award(points=45_000, cabin=PE), award(points=20_000, cabin=Y, who=cy), flights="XX1")
    # Cheaper, but Ana & Ben would be in their second choice.
    ana_ben_second = proposal(award(points=15_000, cabin=Y), award(points=15_000, cabin=Y, who=cy), flights="XX2")

    result = picks([ana_ben_second, both_first], brief(ANA_BEN, cy), NOW)

    assert result.fewest_points.proposal_id == proposal_id(both_first)
    assert result.least_cash is None


def test_a_proposal_with_unknown_cash_cannot_be_least_cash():
    no_taxes = proposal(award(points=50_000, taxes=None), flights="XX1")
    priced = proposal(award(points=40_000, taxes="300"), flights="XX2")

    result = picks([no_taxes, priced], brief(), NOW)

    assert result.fewest_points.proposal_id == proposal_id(priced)
    assert result.least_cash is None
    assert result.trade is None


def test_a_proposal_no_card_reaches_cannot_be_fewest_points():
    unreachable = proposal(award(points=10_000, taxes="5"), flights="XX1")
    unreachable = replace(
        unreachable, choices=(replace(unreachable.choices[0], transfers=()),)
    )
    reachable = proposal(award(points=40_000, taxes="300"), flights="XX2")

    result = picks([unreachable, reachable], brief(), NOW)

    assert result.fewest_points.proposal_id == proposal_id(reachable)
    assert result.least_cash.proposal_id == proposal_id(unreachable)
    assert result.trade is None


def test_fewest_points_ties_go_to_less_cash_then_fewer_stops():
    dearer = proposal(award(points=30_000, taxes="90"), flights="XX1")
    one_stop = proposal(award(points=30_000, taxes="40"), flights="XX2", stops=1)
    nonstop = proposal(award(points=30_000, taxes="40"), flights="XX3")

    result = picks([dearer, one_stop, nonstop], brief(), NOW)

    assert result.fewest_points.proposal_id == proposal_id(nonstop)


def test_least_cash_ties_go_to_fewer_points_then_fewer_stops():
    fewest = proposal(award(points=20_000, taxes="90"), flights="XX0")
    more_points = proposal(award(points=45_000, taxes="10"), flights="XX1")
    one_stop = proposal(award(points=35_000, taxes="10"), flights="XX2", stops=1)
    nonstop = proposal(award(points=35_000, taxes="10"), flights="XX3")

    result = picks([fewest, more_points, one_stop, nonstop], brief(), NOW)

    assert result.least_cash.proposal_id == proposal_id(nonstop)


def test_an_economy_only_brief_picks_economy_without_naming_cabins():
    dee = group("Dee", cabins=(Y,))
    fewer_points = proposal(award(points=12_000, taxes="60", cabin=Y, who=dee), flights="XX1")
    less_cash = proposal(award(points=18_000, taxes="6", cabin=Y, who=dee), flights="XX2")

    result = picks([fewer_points, less_cash], brief(dee), NOW)

    assert result.fewest_points.proposal_id == proposal_id(fewer_points)
    assert result.least_cash.proposal_id == proposal_id(less_cash)
    assert result.fewest_points.cabins is None
    assert result.trade == Trade(more_points=6_000, saves_usd=Decimal("54"))  # one seat: $60 - $6


def test_old_prices_and_extra_nights_carry_onto_the_pick():
    hub = hub_and_onward()
    old = datetime(2027, 3, 5, tzinfo=UTC)
    hub = replace(hub, choices=(replace(hub.choices[0], last_seen=old),))

    result = picks([hub, direct()], brief(), NOW)

    assert result.fewest_points.proposal_id == proposal_id(hub)
    assert result.fewest_points.cost.nights == 1
    assert [p.last_seen for p in result.fewest_points.cost.old_prices] == [old]


def test_no_proposals_means_no_picks():
    result = picks([], brief(), NOW)

    assert (result.fewest_points, result.least_cash, result.trade) == (None, None, None)
