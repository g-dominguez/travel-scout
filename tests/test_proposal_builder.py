"""Tests at the Proposal builder seam: a Brief, award seats and the Transfer
Partner list in, ranked and labeled Proposals out. Award seats are made up."""

from dataclasses import replace
from datetime import UTC, date, datetime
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


def test_a_flight_landing_after_arrive_by_with_no_stretch_is_never_proposed():
    # Arrive by July 19, no Stretch. The flight leaves the 19th, lands the 20th.
    late = dict(departs_on=date(2027, 7, 19), departs_at="2027-07-19T17:00:00",
                arrives_at="2027-07-20T08:30:00")
    seats = [seat(cabin=PE, **late), seat(cabin=Y, points_per_seat=30_000, **late)]

    result = build_proposals(europe_brief(), seats, EUROPE_PARTNERS, TODAY)

    assert result.proposals == ()


def test_a_flight_landing_inside_the_arrive_by_stretch_is_proposed_and_labeled_stretched():
    brief = replace(europe_brief(), arrive_by_stretch_days=1)
    late = dict(departs_on=date(2027, 7, 19), departs_at="2027-07-19T17:00:00",
                arrives_at="2027-07-20T08:30:00")
    seats = [seat(cabin=PE, **late), seat(cabin=Y, points_per_seat=30_000, **late)]

    result = build_proposals(brief, seats, EUROPE_PARTNERS, TODAY)

    [proposal] = result.proposals
    assert proposal.labels == ("stretched",)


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


# --- Proposal details ---------------------------------------------------------


def choice_for(proposal, label):
    [choice] = [c for c in proposal.choices if c.booking_group == label]
    return choice


def test_an_or_line_offers_a_cheaper_acceptable_cabin_on_the_same_flights():
    seats = [seat(cabin=PE, points_per_seat=55_000), seat(cabin=Y, points_per_seat=30_000)]

    [proposal] = build_proposals(europe_brief(), seats, EUROPE_PARTNERS, TODAY).proposals

    assert choice_for(proposal, "Ana & Ben").or_line == (
        "or economy on aeroplan, 30,000 points per seat"
    )
    # Cleo & Dev accept only premium economy; Eli & Fay are already in economy.
    assert choice_for(proposal, "Cleo & Dev").or_line is None
    assert choice_for(proposal, "Eli & Fay").or_line is None


def test_no_or_line_when_the_cheaper_cabin_has_too_few_seats_for_the_group():
    # Economy has 3 left: Eli & Fay take 2, so Ana & Ben can't both move down.
    seats = [
        seat(cabin=PE, points_per_seat=55_000),
        seat(cabin=Y, points_per_seat=30_000, seats_left=3),
    ]

    [proposal] = build_proposals(europe_brief(), seats, EUROPE_PARTNERS, TODAY).proposals

    assert choice_for(proposal, "Ana & Ben").or_line is None


def test_each_booking_group_shows_which_of_its_cards_transfer_and_at_what_ratio():
    transfer_partners = TransferPartnerList(
        partners=(
            TransferPartner(AMEX, "aeroplan"),
            TransferPartner(CAPITAL_ONE, "aeroplan", card_points=4, program_points=3),
        ),
        last_checked=CHECKED_ON,
    )
    seats = [seat(cabin=PE), seat(cabin=Y, points_per_seat=30_000)]

    [proposal] = build_proposals(europe_brief(), seats, transfer_partners, TODAY).proposals

    assert choice_for(proposal, "Ana & Ben").transfer_lines == ("Amex to aeroplan, 1:1",)
    assert choice_for(proposal, "Cleo & Dev").transfer_lines == (
        "Capital One to aeroplan, 4:3 (not 1:1)",
    )


def test_flight_details_show_flight_numbers_local_departure_time_and_stops():
    seats = [
        seat(
            flight_numbers="XX100, XX101",
            departs_at="2027-07-18T10:00:00",
            stops=1,
            connections=("YUL",),
        ),
        seat(cabin=Y, points_per_seat=30_000, flight_numbers="XX100, XX101", stops=1),
    ]

    [proposal] = build_proposals(europe_brief(), seats, EUROPE_PARTNERS, TODAY).proposals

    assert proposal.flight_line == (
        "XX100, XX101: NCE to LAX, leaves Sun 18 Jul 2027 at 10:00 local, 1 stop (YUL)"
    )


def test_a_nonstop_flight_with_no_time_given_says_so():
    [proposal] = build_proposals(
        solo_brief(),
        [solo_seat(departs_at=None)],
        partners((CHASE, "aeroplan")),
        TODAY,
    ).proposals

    assert proposal.flight_line == (
        "XX200: BOS to HND, leaves Wed 3 Mar 2027, time not given, nonstop"
    )


def test_each_booking_groups_seat_shows_mixed_cabin_and_last_seen():
    seen = datetime(2027, 1, 31, 14, 5, tzinfo=UTC)
    seats = [
        seat(cabin=PE, mixed_cabin_pct=20, last_seen=seen),
        seat(cabin=Y, points_per_seat=30_000, last_seen=None),
    ]

    [proposal] = build_proposals(europe_brief(), seats, EUROPE_PARTNERS, TODAY).proposals

    ana_and_ben = choice_for(proposal, "Ana & Ben")
    assert ana_and_ben.mixed_cabin_line == (
        "Mixed Cabin: 20% of the distance is below premium economy"
    )
    assert ana_and_ben.last_seen_line == "Last Seen 31 Jan 2027 14:05 UTC"
    eli_and_fay = choice_for(proposal, "Eli & Fay")
    assert eli_and_fay.mixed_cabin_line is None
    assert eli_and_fay.last_seen_line == "Last Seen not given"


def test_a_booking_link_is_given_once_for_each_program_booked():
    seats = [
        seat(program="aeroplan", cabin=PE, booking_link="https://example.test/aeroplan"),
        seat(
            program="flyingblue",
            cabin=Y,
            points_per_seat=30_000,
            booking_link="https://example.test/flyingblue",
        ),
    ]

    [proposal] = build_proposals(europe_brief(), seats, EUROPE_PARTNERS, TODAY).proposals

    assert proposal.booking_links == (
        ("aeroplan", "https://example.test/aeroplan"),
        ("flyingblue", "https://example.test/flyingblue"),
    )


def test_a_proposal_over_the_cash_limit_is_flagged_not_dropped():
    # Cash Limit $2,500. Taxes: 4 x $450 + 2 x $428 = $2,656, about $160 over.
    seats = [
        seat(cabin=PE, taxes_per_seat=usd("450")),
        seat(cabin=Y, points_per_seat=30_000, taxes_per_seat=usd("428")),
    ]

    [proposal] = build_proposals(europe_brief(), seats, EUROPE_PARTNERS, TODAY).proposals

    assert proposal.cash_limit_status == "about $160 over"
    assert "over Cash Limit" in proposal.labels


def test_a_proposal_under_the_cash_limit_says_by_about_how_much():
    # 6 x $100 = $600 against $2,500.
    seats = [seat(cabin=PE), seat(cabin=Y, points_per_seat=30_000)]

    [proposal] = build_proposals(europe_brief(), seats, EUROPE_PARTNERS, TODAY).proposals

    assert proposal.cash_limit_status == "about $1,900 under"
    assert "over Cash Limit" not in proposal.labels


def test_cash_limit_status_is_unknown_when_taxes_are_missing_or_not_in_usd():
    gus = partners((CHASE, "aeroplan"))
    [missing] = build_proposals(
        solo_brief(), [solo_seat(taxes_per_seat=None)], gus, TODAY
    ).proposals
    [euros] = build_proposals(
        solo_brief(), [solo_seat(taxes_per_seat=Money(Decimal("80"), "EUR"))], gus, TODAY
    ).proposals

    assert missing.cash_limit_status == "unknown: taxes not given for every seat"
    assert euros.cash_limit_status == "unknown: taxes are in EUR"
    assert "over Cash Limit" not in missing.labels + euros.labels


def test_every_proposal_carries_the_warning_to_confirm_seats_before_transferring():
    [proposal] = build_proposals(
        solo_brief(), [solo_seat()], partners((CHASE, "aeroplan")), TODAY
    ).proposals

    assert proposal.warning == (
        "Confirm the seats with the airline before transferring any points. "
        "Transfers can't be undone, and the seats shown may be gone."
    )


def test_copy_for_the_group_lists_each_booking_groups_flights_program_points_and_card():
    transfer_partners = TransferPartnerList(
        partners=(
            TransferPartner(AMEX, "aeroplan"),
            TransferPartner(CAPITAL_ONE, "aeroplan", card_points=4, program_points=3),
        ),
        last_checked=CHECKED_ON,
    )
    seats = [
        seat(cabin=PE, booking_link="https://example.test/aeroplan"),
        seat(cabin=Y, points_per_seat=30_000, mixed_cabin_pct=15),
    ]

    [proposal] = build_proposals(europe_brief(), seats, transfer_partners, TODAY).proposals

    assert proposal.copy_for_the_group == (
        "XX100: NCE to LAX, leaves Sun 18 Jul 2027 at 10:00 local, nonstop\n"
        "\n"
        "Ana & Ben (2 seats): premium economy on aeroplan, 55,000 points per seat\n"
        "  Transfer from: Amex to aeroplan, 1:1\n"
        "  Book: https://example.test/aeroplan\n"
        "  or economy on aeroplan, 30,000 points per seat\n"
        "\n"
        "Cleo & Dev (2 seats): premium economy on aeroplan, 55,000 points per seat\n"
        "  Transfer from: Capital One to aeroplan, 4:3 (not 1:1)\n"
        "  Book: https://example.test/aeroplan\n"
        "\n"
        "Eli & Fay (2 seats): economy on aeroplan, 30,000 points per seat\n"
        "  Transfer from: Amex to aeroplan, 1:1\n"
        "  Mixed Cabin: 15% of the distance is below economy\n"
        "\n"
        "Confirm the seats with the airline before transferring any points. "
        "Transfers can't be undone, and the seats shown may be gone."
    )


def test_copy_for_the_group_lists_every_card_that_transfers_and_says_seat_for_one():
    transfer_partners = partners((CHASE, "aeroplan"), (AMEX, "aeroplan"))
    brief = replace(
        solo_brief(),
        booking_groups=(
            replace(solo_brief().booking_groups[0], card_programs=frozenset({CHASE, AMEX})),
        ),
    )

    [proposal] = build_proposals(brief, [solo_seat()], transfer_partners, TODAY).proposals

    assert "Gus (1 seat): business on aeroplan, 85,000 points per seat\n" in (
        proposal.copy_for_the_group
    )
    assert (
        "  Transfer from: Chase to aeroplan, 1:1 or Amex to aeroplan, 1:1\n"
        in proposal.copy_for_the_group
    )


def test_a_proposal_that_needs_positioning_does_not_drop_one_before_positioning_is_priced():
    # Rome to LAX beats Nice to LAX on points and taxes, but getting to Rome
    # isn't priced yet, so Nice to LAX may still be cheaper in cash overall.
    seats = [
        seat(flight_numbers="XX100", cabin=PE, points_per_seat=58_000, taxes_per_seat=usd("200")),
        seat(flight_numbers="XX100", cabin=Y, points_per_seat=35_000, taxes_per_seat=usd("200")),
        seat(origin="FCO", flight_numbers="XX300", cabin=PE, points_per_seat=55_000),
        seat(origin="FCO", flight_numbers="XX300", cabin=Y, points_per_seat=30_000),
    ]

    result = build_proposals(europe_brief(), seats, EUROPE_PARTNERS, TODAY)

    assert sorted(flights(result)) == ["XX100", "XX300"]


def test_a_proposal_that_needs_no_positioning_drops_one_it_beats_that_does():
    seats = [
        seat(flight_numbers="XX100", cabin=PE, points_per_seat=55_000),
        seat(flight_numbers="XX100", cabin=Y, points_per_seat=30_000),
        seat(origin="FCO", flight_numbers="XX300", cabin=PE, points_per_seat=58_000),
        seat(origin="FCO", flight_numbers="XX300", cabin=Y, points_per_seat=35_000, taxes_per_seat=usd("200")),
    ]

    result = build_proposals(europe_brief(), seats, EUROPE_PARTNERS, TODAY)

    assert flights(result) == ["XX100"]


def test_flights_without_flight_numbers_on_different_programs_or_airlines_get_their_own_ids():
    from travel_scout.proposal import proposal_id

    unnumbered = dict(flight_numbers=None, cabin=PE, points_per_seat=40_000)
    seats = [
        seat(program="aeroplan", airlines="XX", **unnumbered),
        seat(program="flyingblue", airlines="XX", **unnumbered),
        seat(program="aeroplan", airlines="YY", **unnumbered),
    ]
    solo_pe = replace(
        solo_brief(),
        origin="NCE",
        destination="LAX",
        leave_no_earlier_than=date(2027, 7, 17),
        arrive_by=date(2027, 7, 19),
        booking_groups=(
            BookingGroup(("Gus",), frozenset({AMEX}), acceptable_cabins=(PE,)),
        ),
        points_limits={PE: solo_brief().points_limits[J]},
    )

    result = build_proposals(
        solo_pe, seats, partners((AMEX, "aeroplan"), (AMEX, "flyingblue")), TODAY
    )

    assert len(result.proposals) == 3
    assert len({proposal_id(p) for p in result.proposals}) == 3
