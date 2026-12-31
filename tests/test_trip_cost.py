"""Tests at the trip-cost seam: one built Proposal and the time the Planner
looks in; card points per card, the best-card total, whole-trip cash, extra
nights and old prices out. Flights, programs and prices are made up."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from travel_scout.brief import Cabin, CardProgram
from travel_scout.money import Money
from travel_scout.proposal import GroupChoice, PartKind, PositioningPart, Proposal
from travel_scout.transfer_partners import TransferPartner
from travel_scout.trip_cost import CardCost, CardPoints, OldPrice, trip_cost

CHASE, AMEX, CAP1 = CardProgram.CHASE, CardProgram.AMEX, CardProgram.CAPITAL_ONE
PE, Y = Cabin.PREMIUM_ECONOMY, Cabin.ECONOMY
NOW = datetime(2027, 3, 10, 12, 0, tzinfo=UTC)


def usd(amount: str) -> Money:
    return Money(Decimal(amount), "USD")


def card(program: str, which: CardProgram, card_points=1, program_points=1):
    return TransferPartner(which, program, card_points, program_points)


def choice(
    group="Ana & Ben",
    program="skyhop",
    points=40_000,
    seats=2,
    cards=(CHASE,),
    ratios=None,
    taxes="50",
    last_seen=NOW,
) -> GroupChoice:
    """`ratios` maps a card to (card_points, program_points); 1:1 otherwise."""
    ratios = ratios or {}
    return GroupChoice(
        booking_group=group,
        cabin=PE,
        program=program,
        points_per_seat=points,
        taxes_per_seat=usd(taxes) if taxes is not None else None,
        seats=seats,
        transfers=tuple(card(program, c, *ratios.get(c, (1, 1))) for c in cards),
        last_seen=last_seen,
    )


def proposal(*choices, positioning=()) -> Proposal:
    return Proposal(
        origin="AAA",
        destination="ZZZ",
        departs_on=date(2027, 5, 1),
        flight_numbers="XX100",
        choices=choices or (choice(),),
        positioning=positioning,
    )


def test_a_one_to_one_card_costs_the_award_points_for_every_seat():
    cost = trip_cost(proposal(choice(points=40_000, seats=2, cards=(CHASE,))), NOW)

    assert cost.card_points == (
        CardPoints("Ana & Ben", "skyhop", (CardCost(CHASE, 80_000),)),
    )
    assert cost.best_card_points == 80_000


def test_cards_that_are_not_one_to_one_cost_more_rounded_up_to_whole_points():
    # 56,300 program points: 5:4 is 70,375 exactly, 5:3 is 93,833.3 so 93,834.
    one_group = choice(
        points=56_300,
        seats=1,
        cards=(CAP1, AMEX, CHASE),
        ratios={AMEX: (5, 4), CAP1: (5, 3)},
    )

    cost = trip_cost(proposal(one_group), NOW)

    assert cost.card_points[0].cards == (CardCost(CHASE, 56_300), CardCost(AMEX, 70_375), CardCost(CAP1, 93_834))
    assert cost.best_card_points == 56_300


def test_an_award_no_card_of_the_group_reaches_has_no_card_cost_and_no_total():
    cost = trip_cost(proposal(choice(program="lonelymiles", cards=())), NOW)

    assert cost.card_points == (CardPoints("Ana & Ben", "lonelymiles", ()),)
    assert cost.best_card_points is None


def award_leg(*choices, on=date(2027, 5, 1), cost="20") -> PositioningPart:
    """An award flight from where the award flight lands on to ZZZ."""
    return PositioningPart(
        kind=PartKind.FLIGHT,
        origin="YYY",
        destination="ZZZ",
        on=on,
        cost=usd(cost) if cost is not None else None,
        labels=("award", "separate tickets"),
        choices=choices,
    )


def test_an_award_positioning_leg_on_another_program_adds_its_own_best_card():
    flight = choice(points=30_000, seats=2, cards=(CHASE, CAP1), ratios={CAP1: (5, 3)})
    leg = choice(program="bluemiles", points=10_000, seats=2, cards=(CAP1,))

    cost = trip_cost(proposal(flight, positioning=(award_leg(leg),)), NOW)

    assert cost.card_points == (
        CardPoints("Ana & Ben", "skyhop", (CardCost(CHASE, 60_000), CardCost(CAP1, 100_000))),
        CardPoints("Ana & Ben", "bluemiles", (CardCost(CAP1, 20_000),)),
    )
    assert cost.best_card_points == 80_000


def test_two_booking_groups_each_use_their_own_cheapest_card():
    ana = choice(group="Ana & Ben", points=30_000, seats=2, cards=(CHASE,))
    cleo = choice(
        group="Cleo", points=30_000, seats=1, cards=(AMEX, CAP1),
        ratios={AMEX: (5, 4), CAP1: (5, 3)},
    )

    cost = trip_cost(proposal(ana, cleo), NOW)

    assert [p.cards[0] for p in cost.card_points] == [CardCost(CHASE, 60_000), CardCost(AMEX, 37_500)]
    assert cost.best_card_points == 97_500


def ride(kind=PartKind.TRAIN, cost="300", on=date(2027, 4, 30)) -> PositioningPart:
    """A cash train or flight from the Brief's origin to the hub."""
    return PositioningPart(
        kind=kind,
        origin="AAA",
        destination="HUB",
        on=on,
        cost=Money(Decimal(cost), "USD") if cost is not None else None,
    )


def stay(nights=1, cost="400", on=date(2027, 4, 30)) -> PositioningPart:
    return PositioningPart(
        kind=PartKind.STAY,
        origin="HUB",
        destination="HUB",
        on=on,
        cost=Money(Decimal(cost), "USD") if cost is not None else None,
        nights=nights,
    )


def test_cash_is_award_taxes_plus_every_ride_but_not_the_stay():
    flight = choice(taxes="50", seats=2)  # $100 for both seats
    leg = award_leg(choice(program="bluemiles", taxes="10"), cost="20")

    cost = trip_cost(
        proposal(flight, positioning=(ride(cost="300"), stay(cost="400"), leg)), NOW
    )

    assert cost.cash_usd == Decimal("420")
    assert cost.cash_unknown is None


def test_a_ride_with_no_price_makes_cash_unknown_and_says_which():
    cost = trip_cost(proposal(positioning=(ride(cost=None),)), NOW)

    assert cost.cash_usd is None
    assert cost.cash_unknown == "no price found for AAA to HUB train on Fri 30 Apr 2027"


def test_a_ride_whose_price_lookup_failed_says_so():
    failed = replace(ride(cost=None), lookup_failed=True)

    cost = trip_cost(proposal(positioning=(failed,)), NOW)

    assert cost.cash_unknown == "price lookup failed for AAA to HUB train on Fri 30 Apr 2027"


def test_taxes_not_given_make_cash_unknown():
    cost = trip_cost(proposal(choice(taxes=None)), NOW)

    assert cost.cash_usd is None
    assert cost.cash_unknown == "taxes not given for every seat"


def test_a_price_not_in_usd_makes_cash_unknown_and_says_which():
    gbp_ride = PositioningPart(
        kind=PartKind.FLIGHT,
        origin="AAA",
        destination="HUB",
        on=date(2027, 4, 30),
        cost=Money(Decimal("90"), "GBP"),
    )
    eur_taxes = replace(choice(), taxes_per_seat=Money(Decimal("50"), "EUR"))

    ride_cost = trip_cost(proposal(positioning=(gbp_ride,)), NOW)
    taxes_cost = trip_cost(proposal(eur_taxes), NOW)

    assert ride_cost.cash_usd is None
    assert ride_cost.cash_unknown == "AAA to HUB flight on Fri 30 Apr 2027 is in GBP"
    assert taxes_cost.cash_usd is None
    assert taxes_cost.cash_unknown == "taxes are in EUR"


def test_extra_nights_add_up_over_every_stay():
    assert trip_cost(proposal(), NOW).nights == 0
    assert trip_cost(proposal(positioning=(stay(nights=2),)), NOW).nights == 2
    two_stays = (stay(nights=1), ride(), stay(nights=2, on=date(2027, 5, 2)))
    assert trip_cost(proposal(positioning=two_stays), NOW).nights == 3


THREE_DAYS = timedelta(days=3)


def test_a_price_seen_exactly_3_days_ago_is_not_old_and_one_seen_longer_ago_is():
    seen_3_days_ago = choice(last_seen=NOW - THREE_DAYS)
    seen_longer_ago = NOW - THREE_DAYS - timedelta(minutes=1)
    leg = award_leg(choice(program="bluemiles", last_seen=seen_longer_ago))

    cost = trip_cost(proposal(seen_3_days_ago, positioning=(leg,)), NOW)

    assert cost.old_prices == (
        OldPrice("Ana & Ben", "bluemiles", seen_longer_ago, leg="YYY to ZZZ flight on Sat 1 May 2027"),
    )


def test_an_award_flight_seen_long_ago_is_old():
    seen = datetime(2027, 3, 1, 9, 30, tzinfo=UTC)

    cost = trip_cost(proposal(choice(last_seen=seen)), NOW)

    assert cost.old_prices == (OldPrice("Ana & Ben", "skyhop", seen, leg=None),)


def test_a_price_with_no_last_seen_is_not_called_old():
    assert trip_cost(proposal(choice(last_seen=None)), NOW).old_prices == ()
