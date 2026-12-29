"""Tests at the alert decider seam: the current Proposals and the alert history
in, emails to send out. Flights and prices are made up."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from travel_scout.alerts import AlertHistory, decide_alerts
from travel_scout.brief import Cabin
from travel_scout.money import Money
from travel_scout.proposal import (
    GroupChoice,
    PartKind,
    PositioningPart,
    Proposal,
    SeatCount,
)

from briefs import europe_brief

PE, Y = Cabin.PREMIUM_ECONOMY, Cabin.ECONOMY
PLANNER = "planner@example.com"
THREAD = "https://travel-scout.example/briefs/brief-1"
RULE = "━" * 20  # above and below each day heading
MONDAY = datetime(2027, 2, 1, 12, tzinfo=UTC)


def usd(amount: str) -> Money:
    return Money(Decimal(amount), "USD")


JUL_17, JUL_18 = date(2027, 7, 17), date(2027, 7, 18)


def proposal(
    flight="XX100",
    points=55_000,
    taxes="100",
    seats_left=9,
    labels=(),
    origin="NCE",
    on=JUL_18,
    at="10:00",
    cabin=PE,
    choices=None,
    positioning=(),
) -> Proposal:
    """A made-up flight to LAX: six Travelers in one cabin, from Nice unless
    `origin` says otherwise."""
    return Proposal(
        origin=origin,
        destination="LAX",
        departs_on=on,
        departs_at=f"{on.isoformat()}T{at}:00",
        flight_numbers=flight,
        choices=choices
        or (
            GroupChoice(
                booking_group="Ana & Ben & Cleo & Dev & Eli & Fay",
                cabin=cabin,
                program="aeroplan",
                points_per_seat=points,
                taxes_per_seat=usd(taxes),
                seats=6,
            ),
        ),
        positioning=positioning,
        labels=labels,
        seats=(SeatCount(cabin, "aeroplan", left=seats_left, needed=6),),
    )


def decide(proposals, history=None, now=MONDAY):
    return decide_alerts(
        europe_brief(),
        proposals,
        history or AlertHistory(),
        now=now,
        to=PLANNER,
        thread_link=THREAD,
    )


def test_a_new_proposal_on_the_list_is_alerted_at_once_with_a_link_to_the_thread():
    decision = decide([proposal()])

    [email] = decision.emails
    assert email.to == PLANNER
    assert "XX100" in email.body
    assert THREAD in email.body


def test_the_same_flight_is_not_alerted_twice():
    first = decide([proposal()])

    second = decide([proposal()], first.history, now=MONDAY + timedelta(hours=4))

    assert second.emails == ()


def test_a_flight_already_alerted_is_alerted_again_when_its_points_drop():
    first = decide([proposal(points=55_000)])

    second = decide([proposal(points=50_000)], first.history)

    [email] = second.emails
    assert "10:00  XX100 to LAX  ▼ WAS 55k\n" in email.body
    assert "   PE 50k + $100 · all 6 seats\n" in email.body


def test_a_flight_is_alerted_again_when_its_taxes_drop_and_its_points_do_not_rise():
    first = decide([proposal(taxes="100")])

    second = decide([proposal(taxes="80")], first.history)

    [email] = second.emails
    assert "XX100 to LAX  ▼ PRICE DROPPED\n" in email.body
    assert "   PE 55k + $80 · all 6 seats\n" in email.body


def test_a_flight_whose_price_rises_is_not_alerted_again():
    first = decide([proposal(points=55_000, taxes="100")])

    second = decide([proposal(points=60_000, taxes="80")], first.history)

    assert second.emails == ()


def test_a_flight_is_alerted_again_when_its_seats_fall_below_travelers_plus_one():
    # Six Travelers: 7 seats left is still one to spare, 6 is not.
    first = decide([proposal(seats_left=9)])
    still_a_spare = decide([proposal(seats_left=7)], first.history)

    running_low = decide([proposal(seats_left=6)], still_a_spare.history)

    assert still_a_spare.emails == ()
    [email] = running_low.emails
    assert "XX100 to LAX  ⚠ FEW SEATS\n" in email.body
    assert "premium economy, aeroplan: 6 left, need 6" in email.body


def test_a_flight_already_alerted_as_low_on_seats_is_not_alerted_again_while_it_stays_low():
    first = decide([proposal(seats_left=9)])
    low = decide([proposal(seats_left=6)], first.history)

    still_low = decide([proposal(seats_left=6)], low.history)

    assert still_low.emails == ()


def test_a_flight_is_alerted_again_when_it_drops_out_of_availability_and_comes_back():
    first = decide([proposal()])
    gone = decide([], first.history)

    back = decide([proposal()], gone.history)

    assert gone.emails == ()
    [email] = back.emails
    assert "XX100 to LAX  ↺ BACK\n" in email.body


def test_a_flight_that_stays_on_the_list_is_shown_without_a_label_when_another_is_new():
    first = decide([proposal(flight="XX100")])

    second = decide([proposal(flight="XX100"), proposal(flight="XX300")], first.history)

    [email] = second.emails
    assert "XX300 to LAX  ★ NEW\n" in email.body
    assert "XX100 to LAX\n" in email.body


def test_a_stretched_proposal_is_alerted_and_says_it_is_stretched():
    decision = decide([proposal(points=65_000, labels=("stretched",))])

    [email] = decision.emails
    assert "nonstop · Aeroplan · same day · stretched" in email.body
    assert "   PE 65k + $100 · all 6 seats\n" in email.body
    assert "390,000" not in email.body  # per seat only, never totals


def test_a_weekly_summary_goes_out_a_week_after_the_first_decision():
    first = decide([proposal()], now=MONDAY)
    six_days_on = decide([proposal()], first.history, now=MONDAY + timedelta(days=6))

    a_week_on = decide(
        [proposal()], six_days_on.history, now=MONDAY + timedelta(days=7)
    )

    assert six_days_on.emails == ()
    [summary] = a_week_on.emails
    assert summary.subject == "Travel Scout weekly summary: NCE to LAX"
    assert "1 Proposal alerted this week." in summary.body
    assert "XX100" in summary.body
    assert THREAD in summary.body


def test_the_next_weekly_summary_goes_out_even_when_nothing_is_new():
    first = decide([proposal()], now=MONDAY)
    week_one = decide([proposal()], first.history, now=MONDAY + timedelta(days=7))

    week_two = decide([proposal()], week_one.history, now=MONDAY + timedelta(days=14))

    [summary] = week_two.emails
    assert summary.subject == "Travel Scout weekly summary: NCE to LAX"
    assert "Nothing new this week." in summary.body
    assert "XX100" in summary.body


def test_a_weekly_summary_goes_out_when_there_are_no_proposals_at_all():
    first = decide([], now=MONDAY)

    a_week_on = decide([], first.history, now=MONDAY + timedelta(days=7))

    [summary] = a_week_on.emails
    assert "Nothing new this week." in summary.body
    assert "No Proposals on the list now. The Brief is still running." in summary.body


def unnumbered(program: str, airlines: str = "XX") -> Proposal:
    """A Nice to LAX Proposal on a flight the source gave no numbers for."""
    p = proposal(flight=None)
    choice = replace(p.choices[0], program=program)
    return replace(p, choices=(choice,), airlines=airlines,
                   seats=(SeatCount(PE, program, left=9, needed=6),))


def test_flights_without_flight_numbers_on_different_programs_are_each_alerted():
    decision = decide([unnumbered("aeroplan"), unnumbered("flyingblue")])

    [email] = decision.emails
    assert email.body.count("★ NEW") == 2

    later = decide([unnumbered("aeroplan"), unnumbered("flyingblue", airlines="YY")],
                   decision.history)
    [email] = later.emails
    assert email.body.count("★ NEW") == 1


def test_a_flight_without_numbers_alerted_under_the_old_key_is_not_alerted_again():
    # Alert histories stored before the key held the program and airlines.
    old_key = ("NCE", "LAX", date(2027, 7, 18), None, "2027-07-18T10:00:00")
    from travel_scout.alerts import AlertedFlight

    history = AlertHistory(
        flights={old_key: AlertedFlight(330_000, usd("600"))}, started=MONDAY
    )

    decision = decide([unnumbered("aeroplan")], history, now=MONDAY + timedelta(hours=1))

    assert decision.emails == ()
    assert old_key not in decision.history.flights
    again = decide([unnumbered("aeroplan")], decision.history, now=MONDAY + timedelta(hours=2))
    assert again.emails == ()


def in_order(text: str, *parts: str) -> bool:
    """Each part appears in the text after the one before it."""
    at = 0
    for part in parts:
        found = text.find(part, at)
        if found < 0:
            return False
        at = found + len(part)
    return True


def test_the_alert_email_has_a_section_per_day_and_hubs_in_the_tabs_order():
    # Made-up flights: London offers premium economy, Nice only economy.
    decision = decide([
        proposal(flight="XX100", on=JUL_18),
        proposal(flight="XX200", origin="NCE", cabin=Y, points=30_000, on=JUL_17),
        proposal(flight="XX300", origin="LHR", on=JUL_17),
    ])

    [email] = decision.emails
    assert in_order(
        email.body,
        "━━━━━━━━━━━━━━━━━━━━\nSAT, JUL 17, LEAVING EUROPE\n━━━━━━━━━━━━━━━━━━━━\n",
        "▸ LONDON\n", "XX300",
        "▸ NICE\n", "XX200",
        "━━━━━━━━━━━━━━━━━━━━\nSUN, JUL 18, LEAVING EUROPE\n━━━━━━━━━━━━━━━━━━━━\n",
        "▸ NICE\n", "XX100",
    )


def test_a_hub_shows_its_top_3_lines_and_links_the_rest_to_the_tab():
    # Five made-up Paris flights; lower points per seat rank first.
    flights = [
        proposal(flight=f"XX{n}00", origin="CDG", points=50_000 + n * 1_000, at=f"1{n}:00")
        for n in range(1, 6)
    ]

    [email] = decide(flights).emails

    assert in_order(email.body, "XX100", "XX200", "XX300")
    assert "XX400" not in email.body
    assert "XX500" not in email.body
    assert (
        f"   +2 more in Paris (2 new):\n   {THREAD}?day=2027-07-18&hub=Paris" in email.body
    )


def test_the_more_link_says_nothing_new_when_only_the_top_3_changed():
    flights = [
        proposal(flight=f"XX{n}00", origin="CDG", points=50_000 + n * 1_000)
        for n in range(1, 5)
    ]
    first = decide(flights[:3])

    second = decide(flights[:3] + [replace(flights[0], departs_at="2027-07-18T09:00:00")],
                    first.history)

    [email] = second.emails
    assert "XX100 to LAX  ★ NEW\n" in email.body
    assert f"   +1 more in Paris:\n   {THREAD}?day=2027-07-18&hub=Paris" in email.body


def test_a_hub_header_says_how_to_get_there_from_nice_and_the_cost_per_person():
    # Made-up fares for all six Travelers: $300 to fly, $600 for the hotel.
    to_paris = (
        PositioningPart(PartKind.FLIGHT, "NCE", "CDG", JUL_17, usd("300")),
        PositioningPart(PartKind.STAY, "CDG", "CDG", JUL_17, usd("600"), nights=1),
    )

    [email] = decide([
        proposal(flight="XX100"),
        proposal(flight="XX300", origin="CDG", positioning=to_paris),
    ]).emails

    assert "▸ PARIS\n   flight NCE to CDG, 1 night in CDG, $150/person\n" in email.body
    assert "▸ NICE\n   leave from home\n" in email.body


def test_a_hub_header_says_when_the_price_to_get_there_is_unknown():
    by_train = (PositioningPart(PartKind.TRAIN, "NCE", "CDG", JUL_18, None),)

    [email] = decide([proposal(origin="CDG", positioning=by_train)]).emails

    assert "▸ PARIS\n   train NCE to CDG, price unknown\n" in email.body


def test_the_alert_subject_says_how_many_changed_the_route_and_the_days():
    first = decide([proposal(flight="XX100", on=JUL_17)])

    second = decide(
        [
            proposal(flight="XX100", on=JUL_17),
            proposal(flight="XX200", on=JUL_18),
            proposal(flight="XX300", on=JUL_18, at="12:00"),
        ],
        first.history,
    )

    assert first.emails[0].subject == "Travel Scout: 1 change, NCE to LAX, Jul 17"
    [email] = second.emails
    assert email.subject == "Travel Scout: 2 changes, NCE to LAX, Jul 17-18"


def test_the_alert_subject_names_both_months_when_the_days_span_two():
    [email] = decide([
        proposal(flight="XX100", on=date(2027, 7, 31)),
        proposal(flight="XX200", on=date(2027, 8, 1)),
    ]).emails

    assert email.subject == "Travel Scout: 2 changes, NCE to LAX, Jul 31-Aug 1"


def test_the_weekly_summary_is_grouped_like_the_alert_but_without_change_labels():
    flights = [
        proposal(flight=f"XX{n}00", origin="CDG", points=50_000 + n * 1_000)
        for n in range(1, 5)
    ] + [proposal(flight="XX900", on=JUL_17)]
    first = decide(flights, now=MONDAY)

    [summary] = decide(flights, first.history, now=MONDAY + timedelta(days=7)).emails

    assert in_order(
        summary.body,
        "5 Proposals alerted this week.",
        "SAT, JUL 17, LEAVING EUROPE", "▸ NICE", "10:00  XX900 to LAX\n",
        "SUN, JUL 18, LEAVING EUROPE", "▸ PARIS", "XX100", "XX200", "XX300",
        f"   +1 more in Paris:\n   {THREAD}?day=2027-07-18&hub=Paris",
        THREAD,
    )
    assert "XX400" not in summary.body
    assert "★ NEW" not in summary.body
    assert "WHAT CHANGED" not in summary.body


def test_a_line_with_mixed_cabins_shows_each_cabins_points_per_seat_and_seats():
    mixed = (
        GroupChoice("Ana & Ben & Cleo & Dev", PE, "aeroplan", 55_000, usd("100"), seats=4),
        GroupChoice("Eli & Fay", Y, "aeroplan", 32_500, None, seats=2),
    )

    [email] = decide([proposal(choices=mixed)]).emails

    assert in_order(
        email.body,
        "10:00  XX100 to LAX  ★ NEW\n",
        "   PE 55k + $100 · 4 seats\n",
        "   Eco 32.5k · 2 seats\n",
        "   nonstop · Aeroplan · same day\n",
    )


def test_booking_groups_with_the_same_price_share_one_line_with_the_seat_count():
    same = (
        GroupChoice("Ana & Ben", PE, "aeroplan", 55_000, usd("100"), seats=2),
        GroupChoice("Cleo", PE, "aeroplan", 55_000, usd("100"), seats=1),
        GroupChoice("Dev & Eli & Fay", PE, "aeroplan", 55_000, usd("100"), seats=3),
    )

    [email] = decide([proposal(choices=same)]).emails

    assert "   PE 55k + $100 · all 6 seats\n" in email.body
    assert "Cleo" not in email.body


def test_a_line_names_the_loyalty_program_the_way_people_say_it():
    on_flying_blue = (GroupChoice("Ana & Ben", PE, "flyingblue", 55_000, usd("100"), seats=6),)

    [email] = decide([proposal(choices=on_flying_blue)]).emails

    assert "   nonstop · Flying Blue · same day\n" in email.body
    assert "flyingblue" not in email.body


def test_separate_tickets_is_said_once_at_the_top_when_every_proposal_is():
    tickets = ("separate tickets",)

    [email] = decide([
        proposal(flight="XX100", labels=tickets),
        proposal(flight="XX200", origin="CDG", labels=tickets),
    ]).emails

    assert "Points are per seat; every Proposal is separate tickets.\n" in email.body
    assert email.body.count("separate tickets") == 1


def test_separate_tickets_stays_on_the_line_when_only_some_proposals_are():
    [email] = decide([
        proposal(flight="XX100", labels=("separate tickets",)),
        proposal(flight="XX200", origin="CDG"),
    ]).emails

    assert "Points are per seat.\n" in email.body
    assert "   nonstop · Aeroplan · same day · separate tickets\n" in email.body


def test_the_alert_opens_with_what_changed_per_day_and_hub_and_each_hubs_best_price():
    # Made-up flights. Paris's best price (XX100) is unchanged; it still shows.
    paris_best = proposal(flight="XX100", origin="CDG", points=50_000, on=JUL_17)
    nice_drop = proposal(flight="XX300", cabin=Y, points=32_000, on=JUL_17, at="09:00")
    quiet_day = proposal(flight="XX600", cabin=Y, points=35_000, on=JUL_18)
    first = decide([paris_best, nice_drop, quiet_day])

    second = decide(
        [
            paris_best,
            proposal(flight="XX200", origin="CDG", points=60_000, on=JUL_17, at="12:00"),
            replace(nice_drop, choices=(replace(nice_drop.choices[0], points_per_seat=30_000),)),
            proposal(flight="XX500", cabin=Y, points=31_000, on=JUL_17, at="11:00"),
            quiet_day,
        ],
        first.history,
    )

    [email] = second.emails
    assert email.body.startswith(
        "3 changes: 2 new, 1 price drop.\n"
        "Points are per seat.\n"
        "Top 3 per city; the rest are in the app.\n"
        "\n"
        "WHAT CHANGED\n"
        "Sat, Jul 17\n"
        "  Paris: 1 new · best PE 50k\n"
        "  Nice: 1 new, 1 price drop · best Eco 30k\n"
        "Sun, Jul 18: nothing changed\n"
        "\n"
        f"{RULE}\n"
    )


def test_a_hub_away_from_nice_with_no_way_there_found_says_so():
    [email] = decide([proposal(origin="CDG")]).emails

    assert "▸ PARIS\n   way there not found\n" in email.body
