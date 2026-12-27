"""Tests at the Proposal builder seam: a Brief, award seats and the Transfer
Partner list in, ranked and labeled Proposals out. Award seats are made up."""

from dataclasses import replace
from datetime import date
from decimal import Decimal

from travel_scout.brief import BookingGroup, CardProgram
from travel_scout.money import Money
from travel_scout.ports import AwardSeat
from travel_scout.proposal_builder import build_proposals
from travel_scout.transfer_partners import TransferPartner, TransferPartnerList

from briefs import J, PE, Y, europe_brief, solo_brief

CHASE, AMEX, CAPITAL_ONE = CardProgram.CHASE, CardProgram.AMEX, CardProgram.CAPITAL_ONE
CHECKED_ON = date(2027, 1, 15)
TODAY = date(2027, 2, 1)


def partners(*pairs: tuple[CardProgram, str], last_checked=CHECKED_ON):
    return TransferPartnerList(
        partners=tuple(TransferPartner(card, program) for card, program in pairs),
        last_checked=last_checked,
    )


def usd(amount: str) -> Money:
    return Money(Decimal(amount), "USD")


def seat(**changes) -> AwardSeat:
    """A made-up Nice to LAX seat on flight XX 100."""
    values = dict(
        program="aeroplan",
        origin="NCE",
        destination="LAX",
        departs_on=date(2027, 7, 18),
        cabin=PE,
        points_per_seat=55_000,
        taxes_per_seat=usd("100"),
        seats_left=9,
        departs_at="2027-07-18T10:00:00",
        flight_numbers="XX100",
    )
    return AwardSeat(**(values | changes))


def solo_seat(**changes) -> AwardSeat:
    """A made-up Boston to Tokyo business seat on flight XX 200."""
    defaults = dict(
        origin="BOS",
        destination="HND",
        departs_on=date(2027, 3, 3),
        cabin=J,
        points_per_seat=85_000,
        departs_at="2027-03-03T11:05:00",
        flight_numbers="XX200",
    )
    return seat(**(defaults | changes))


def test_a_booking_group_gets_a_proposal_through_a_program_its_cards_reach():
    result = build_proposals(
        solo_brief(), [solo_seat()], partners((CHASE, "aeroplan")), TODAY
    )

    [proposal] = result.proposals
    [choice] = proposal.choices
    assert choice.booking_group == "Gus"
    assert choice.cabin == J
    assert choice.program == "aeroplan"
    assert choice.points_per_seat == 85_000
    assert proposal.flight_numbers == "XX200"


EUROPE_PARTNERS = partners(
    (CHASE, "united"),
    (AMEX, "aeroplan"),
    (AMEX, "flyingblue"),
    (CAPITAL_ONE, "aeroplan"),
)


def summary(proposal) -> list[tuple[str, str, str, int]]:
    """Each Booking Group's label, cabin, program and points per seat."""
    return [
        (c.booking_group, c.cabin.value, c.program, c.points_per_seat)
        for c in proposal.choices
    ]


def test_three_couples_fly_the_same_flight_each_in_a_cabin_it_accepts():
    seats = [
        seat(cabin=PE, points_per_seat=55_000),
        seat(cabin=Y, points_per_seat=30_000),
    ]

    result = build_proposals(europe_brief(), seats, EUROPE_PARTNERS, TODAY)

    [proposal] = result.proposals
    assert proposal.flight_numbers == "XX100"
    assert summary(proposal) == [
        ("Ana & Ben", "premium economy", "aeroplan", 55_000),
        ("Cleo & Dev", "premium economy", "aeroplan", 55_000),
        ("Eli & Fay", "economy", "aeroplan", 30_000),
    ]


def test_no_proposal_when_a_booking_groups_cards_reach_no_program_with_seats():
    # Cleo & Dev hold only Capital One, which reaches aeroplan, not united.
    seats = [
        seat(program="united", cabin=PE, points_per_seat=50_000),
        seat(program="united", cabin=Y, points_per_seat=30_000),
    ]

    result = build_proposals(europe_brief(), seats, EUROPE_PARTNERS, TODAY)

    assert result.proposals == ()


def test_a_booking_group_is_never_offered_a_cabin_it_did_not_list():
    # Eli & Fay accept only economy; business is all this flight has.
    seats = [seat(cabin=PE), seat(cabin=J, points_per_seat=40_000)]

    result = build_proposals(europe_brief(), seats, EUROPE_PARTNERS, TODAY)

    assert result.proposals == ()


def test_a_seat_over_the_points_limit_is_never_proposed():
    # Gus's business limit is 90,000 with no Stretch.
    result = build_proposals(
        solo_brief(),
        [solo_seat(points_per_seat=90_001)],
        partners((CHASE, "aeroplan")),
        TODAY,
    )

    assert result.proposals == ()


def test_a_seat_inside_the_stretch_is_proposed_and_labeled_stretched():
    # Premium economy: 60,000 with a 10,000 Stretch.
    seats = [seat(cabin=PE, points_per_seat=65_000), seat(cabin=Y, points_per_seat=30_000)]

    result = build_proposals(europe_brief(), seats, EUROPE_PARTNERS, TODAY)

    [proposal] = result.proposals
    assert proposal.labels == ("stretched",)


def test_a_seat_past_the_stretch_is_never_proposed():
    seats = [seat(cabin=PE, points_per_seat=70_001), seat(cabin=Y, points_per_seat=30_000)]

    result = build_proposals(europe_brief(), seats, EUROPE_PARTNERS, TODAY)

    assert result.proposals == ()


def test_a_proposal_within_every_limit_is_not_labeled_stretched():
    seats = [seat(cabin=PE, points_per_seat=60_000), seat(cabin=Y, points_per_seat=35_000)]

    result = build_proposals(europe_brief(), seats, EUROPE_PARTNERS, TODAY)

    [proposal] = result.proposals
    assert "stretched" not in proposal.labels


def test_a_booking_group_falls_back_to_its_next_cabin_when_its_first_is_sold_out():
    # Ana & Ben need two seats; premium economy has one left.
    [ana_and_ben, *_] = europe_brief().booking_groups
    brief = replace(europe_brief(), booking_groups=(ana_and_ben,))
    seats = [seat(cabin=PE, seats_left=1), seat(cabin=Y, points_per_seat=30_000)]

    result = build_proposals(brief, seats, EUROPE_PARTNERS, TODAY)

    [proposal] = result.proposals
    assert summary(proposal) == [("Ana & Ben", "economy", "aeroplan", 30_000)]


def test_booking_groups_in_the_same_cabin_and_program_share_its_seats_left():
    # Three premium economy seats left: only one couple fits. Cleo & Dev
    # accept nothing else, so Ana & Ben move to economy.
    seats = [seat(cabin=PE, seats_left=3), seat(cabin=Y, points_per_seat=30_000)]

    result = build_proposals(europe_brief(), seats, EUROPE_PARTNERS, TODAY)

    [proposal] = result.proposals
    assert summary(proposal) == [
        ("Ana & Ben", "economy", "aeroplan", 30_000),
        ("Cleo & Dev", "premium economy", "aeroplan", 55_000),
        ("Eli & Fay", "economy", "aeroplan", 30_000),
    ]


def six_solo_groups_brief():
    """Six Travelers, each their own Booking Group, all preferring premium economy."""
    names = ("Ana", "Ben", "Cleo", "Dev", "Eli", "Fay")
    groups = tuple(
        BookingGroup(
            travelers=(name,),
            card_programs=frozenset({AMEX if i % 2 else CAPITAL_ONE}),
            acceptable_cabins=(PE, Y),
        )
        for i, name in enumerate(names)
    )
    return replace(europe_brief(), booking_groups=groups)


def test_six_solo_groups_fill_premium_economy_and_the_last_one_flies_economy():
    seats = [seat(cabin=PE, seats_left=5), seat(cabin=Y, points_per_seat=30_000)]

    result = build_proposals(six_solo_groups_brief(), seats, EUROPE_PARTNERS, TODAY)

    [proposal] = result.proposals
    assert [(c.booking_group, c.cabin) for c in proposal.choices] == [
        ("Ana", PE),
        ("Ben", PE),
        ("Cleo", PE),
        ("Dev", PE),
        ("Eli", PE),
        ("Fay", Y),
    ]


def test_seats_left_are_shown_against_seats_needed_for_each_cabin_and_program():
    seats = [
        seat(cabin=PE, seats_left=5),
        seat(cabin=Y, points_per_seat=30_000, seats_left=9),
    ]

    result = build_proposals(europe_brief(), seats, EUROPE_PARTNERS, TODAY)

    [proposal] = result.proposals
    assert [s.text for s in proposal.seats] == [
        "premium economy, aeroplan: 5 left, need 4, tight",
        "economy, aeroplan: 9 left, need 2",
    ]


def test_seats_are_tight_when_at_most_one_is_spare():
    seats = [seat(cabin=PE, seats_left=7)]
    brief = six_solo_groups_brief()

    [proposal] = build_proposals(brief, seats, EUROPE_PARTNERS, TODAY).proposals

    [count] = proposal.seats
    assert count.text == "premium economy, aeroplan: 7 left, need 6, tight"


def test_seats_left_are_marked_unknown_when_the_source_does_not_say():
    seats = [solo_seat(seats_left=None)]

    [proposal] = build_proposals(
        solo_brief(), seats, partners((CHASE, "aeroplan")), TODAY
    ).proposals

    [count] = proposal.seats
    assert count.text == "business, aeroplan: need 1, seats left unknown"


GUS_PARTNERS = partners((CHASE, "aeroplan"), (CHASE, "united"))


def flights(result) -> list[str]:
    return [p.flight_numbers for p in result.proposals]


def test_a_proposal_costing_more_points_and_more_cash_than_another_is_dropped():
    seats = [
        solo_seat(flight_numbers="XX200", points_per_seat=85_000, taxes_per_seat=usd("60")),
        solo_seat(flight_numbers="XX201", points_per_seat=88_000, taxes_per_seat=usd("90")),
    ]

    result = build_proposals(solo_brief(), seats, GUS_PARTNERS, TODAY)

    assert flights(result) == ["XX200"]


def test_a_proposal_that_trades_points_for_cash_is_kept():
    seats = [
        solo_seat(flight_numbers="XX200", points_per_seat=85_000, taxes_per_seat=usd("300")),
        solo_seat(flight_numbers="XX201", points_per_seat=88_000, taxes_per_seat=usd("90")),
    ]

    result = build_proposals(solo_brief(), seats, GUS_PARTNERS, TODAY)

    assert sorted(flights(result)) == ["XX200", "XX201"]


def test_proposals_are_sorted_by_points():
    seats = [
        solo_seat(flight_numbers="XX201", points_per_seat=88_000, taxes_per_seat=usd("10")),
        solo_seat(flight_numbers="XX200", points_per_seat=85_000, taxes_per_seat=usd("90")),
        solo_seat(flight_numbers="XX202", points_per_seat=86_000, taxes_per_seat=usd("50")),
    ]

    result = build_proposals(solo_brief(), seats, GUS_PARTNERS, TODAY)

    assert flights(result) == ["XX200", "XX202", "XX201"]


def test_points_are_counted_for_every_traveler_in_the_cabin_each_group_gets():
    # XX100 puts Ana & Ben in premium economy: 4 x 55,000 + 2 x 30,000 = 280,000.
    # XX300 has two premium economy seats left, which Cleo & Dev need, so
    # Ana & Ben fly economy: 2 x 60,000 + 4 x 30,000 = 240,000. It sorts first.
    seats = [
        seat(flight_numbers="XX100", cabin=PE, points_per_seat=55_000),
        seat(flight_numbers="XX100", cabin=Y, points_per_seat=30_000),
        seat(flight_numbers="XX300", cabin=PE, points_per_seat=60_000, seats_left=2),
        seat(flight_numbers="XX300", cabin=Y, points_per_seat=30_000),
    ]

    result = build_proposals(europe_brief(), seats, EUROPE_PARTNERS, TODAY)

    assert [(p.flight_numbers, p.points) for p in result.proposals] == [
        ("XX300", 240_000),
        ("XX100", 280_000),
    ]


def test_on_equal_points_less_cash_comes_first_then_fewer_stops():
    seats = [
        solo_seat(flight_numbers="XX201", taxes_per_seat=usd("90")),
        solo_seat(flight_numbers="XX202", taxes_per_seat=usd("50"), stops=1),
        solo_seat(flight_numbers="XX203", taxes_per_seat=usd("50"), stops=0),
    ]

    result = build_proposals(solo_brief(), seats, GUS_PARTNERS, TODAY)

    assert flights(result) == ["XX203", "XX202", "XX201"]


def test_warns_when_the_transfer_partner_list_was_checked_more_than_90_days_ago():
    stale = partners((CHASE, "aeroplan"), last_checked=date(2026, 11, 2))  # 91 days

    result = build_proposals(solo_brief(), [solo_seat()], stale, TODAY)

    assert result.warnings == (
        "The Transfer Partner list was last checked on 2026-11-02, more than "
        "90 days ago. Recheck the ratios.",
    )


def test_no_warning_when_the_transfer_partner_list_was_checked_90_days_ago():
    fresh = partners((CHASE, "aeroplan"), last_checked=date(2026, 11, 3))  # 90 days

    result = build_proposals(solo_brief(), [solo_seat()], fresh, TODAY)

    assert result.warnings == ()
