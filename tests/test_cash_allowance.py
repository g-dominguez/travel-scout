"""Approving a Cash Brief: its searches a day must fit the 150-credit daily
allowance alongside the other running Cash Briefs. Worked by hand: each
search is one departure date x one cabin x one origin/destination pair, at 5
credits."""

from dataclasses import replace
from datetime import date

from travel_scout.brief import Cabin, CashPlace
from travel_scout.cash_allowance import allowance_refusal, credits_a_day

from briefs import cash_brief

TODAY = date(2027, 4, 1)


def test_dates_times_cabins_times_routes_at_five_credits_each():
    # 3 dates x 2 cabins x 1 route (a city code is one search) = 6 searches
    assert credits_a_day(cash_brief(), TODAY) == 30
    # Two origin airports make two routes.
    two_airports = replace(cash_brief(), origin=CashPlace(airports=("DEN", "COS")))
    assert credits_a_day(two_airports, TODAY) == 60


def test_stretch_days_add_departure_dates_and_past_dates_drop_out():
    stretched = replace(cash_brief(), arrive_by_stretch_days=2)  # May 4-8
    assert credits_a_day(stretched, TODAY) == 50
    assert credits_a_day(cash_brief(), date(2027, 5, 6)) == 10  # only May 6 left


def test_every_other_day_searches_half_the_dates_each_day_rounding_up():
    assert credits_a_day(replace(cash_brief(), every_other_day=True), TODAY) == 20


def test_a_brief_that_fits_is_not_refused():
    assert allowance_refusal(cash_brief(), others=[], today=TODAY) == []


def test_a_brief_over_the_allowance_alone_is_refused_with_suggestions():
    wide = replace(cash_brief(), arrive_by=date(2027, 5, 23))  # 20 dates, 200 credits

    assert allowance_refusal(wide, others=[], today=TODAY) == [
        "This Brief needs 200 credits a day (40 searches: 20 departure dates "
        "x 2 cabins x 1 route, 5 credits each). Cash Briefs share 150 credits "
        "a day.",
        "To fit, narrow the window to 15 departure dates: 150 credits a day.",
        "To fit, drop premium economy: 100 credits a day.",
        "To fit, search every other day: 100 credits a day.",
    ]


def test_a_suggestion_that_still_wouldnt_fit_says_so():
    wide = replace(cash_brief(), arrive_by=date(2027, 6, 2))  # 30 dates, 300 credits

    assert allowance_refusal(wide, others=[], today=TODAY)[2:] == [
        "To fit, drop premium economy: 150 credits a day.",
        "To fit, search every other day: 150 credits a day.",
    ]
    wider = replace(cash_brief(), arrive_by=date(2027, 6, 12))  # 40 dates, 400
    assert allowance_refusal(wider, others=[], today=TODAY)[2:] == [
        "Dropping premium economy alone isn't enough: 200 credits a day.",
        "Searching every other day alone isn't enough: 200 credits a day.",
    ]


def test_a_brief_over_only_because_of_another_running_cash_brief_is_refused():
    other = replace(cash_brief(), arrive_by=date(2027, 5, 16))  # 13 dates, 130 credits

    assert allowance_refusal(cash_brief(), others=[other], today=TODAY) == [
        "This Brief needs 30 credits a day (6 searches: 3 departure dates "
        "x 2 cabins x 1 route, 5 credits each). Cash Briefs share 150 credits "
        "a day and the other running Cash Briefs use 130, leaving 20.",
        "To fit, narrow the window to 2 departure dates: 20 credits a day.",
        "To fit, drop premium economy: 15 credits a day.",
        "To fit, search every other day: 20 credits a day.",
    ]


def test_with_one_cabin_and_every_other_day_already_only_narrowing_is_suggested():
    brief = replace(
        cash_brief(),
        acceptable_cabins=(Cabin.BUSINESS,),
        every_other_day=True,
        arrive_by=date(2027, 7, 12),  # 70 dates, 35 a day, 175 credits
    )

    assert allowance_refusal(brief, others=[], today=TODAY) == [
        "This Brief needs 175 credits a day (35 searches: 70 departure dates "
        "searched every other day x 1 cabin x 1 route, 5 credits each). Cash "
        "Briefs share 150 credits a day.",
        "To fit, narrow the window to 60 departure dates: 150 credits a day.",
    ]


def test_a_brief_whose_dates_have_all_passed_is_refused():
    assert allowance_refusal(cash_brief(), others=[], today=date(2027, 5, 7)) == [
        "Every departure date has passed (the last was 2027-05-06)."
    ]
