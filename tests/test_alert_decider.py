"""Tests at the alert decider seam: the current Proposals and the alert history
in, emails to send out. Flights and prices are made up."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from travel_scout.alerts import AlertHistory, decide_alerts
from travel_scout.brief import Cabin
from travel_scout.money import Money
from travel_scout.proposal import GroupChoice, Proposal, SeatCount

from briefs import europe_brief

PE, Y = Cabin.PREMIUM_ECONOMY, Cabin.ECONOMY
PLANNER = "planner@example.com"
THREAD = "https://travel-scout.example/briefs/brief-1"
MONDAY = datetime(2027, 2, 1, 12, tzinfo=UTC)


def usd(amount: str) -> Money:
    return Money(Decimal(amount), "USD")


def proposal(
    flight="XX100", points=55_000, taxes="100", seats_left=9, labels=()
) -> Proposal:
    """A made-up Nice to LAX Proposal: six Travelers in premium economy."""
    return Proposal(
        origin="NCE",
        destination="LAX",
        departs_on=date(2027, 7, 18),
        departs_at="2027-07-18T10:00:00",
        flight_numbers=flight,
        choices=(
            GroupChoice(
                booking_group="Ana & Ben & Cleo & Dev & Eli & Fay",
                cabin=PE,
                program="aeroplan",
                points_per_seat=points,
                taxes_per_seat=usd(taxes),
                seats=6,
            ),
        ),
        labels=labels,
        seats=(SeatCount(PE, "aeroplan", left=seats_left, needed=6),),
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
    assert "XX100" in email.body
    assert "price dropped" in email.body


def test_a_flight_is_alerted_again_when_its_taxes_drop_and_its_points_do_not_rise():
    first = decide([proposal(taxes="100")])

    second = decide([proposal(taxes="80")], first.history)

    [email] = second.emails
    assert "price dropped" in email.body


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
    assert "seats running low" in email.body
    assert "6 left, need 6" in email.body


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
    assert "back" in email.body
    assert "XX100" in email.body


def test_a_flight_that_stays_on_the_list_is_not_alerted_again_when_another_flight_is_new():
    first = decide([proposal(flight="XX100")])

    second = decide([proposal(flight="XX100"), proposal(flight="XX300")], first.history)

    [email] = second.emails
    assert "XX300" in email.body
    assert "XX100" not in email.body


def test_a_stretched_proposal_is_alerted_and_says_it_is_stretched():
    decision = decide([proposal(points=65_000, labels=("stretched",))])

    [email] = decision.emails
    assert "stretched" in email.body
    assert "390,000 points" in email.body
    assert "$600.00 taxes and fees" in email.body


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
    assert email.body.count("New:") == 2

    later = decide([unnumbered("aeroplan"), unnumbered("flyingblue", airlines="YY")],
                   decision.history)
    [email] = later.emails
    assert email.body.count("New:") == 1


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
