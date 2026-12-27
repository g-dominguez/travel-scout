from dataclasses import replace

import pytest
from datetime import date

from travel_scout.brief import Cabin, CashLimit, PointsLimit, validate

from briefs import europe_brief, solo_brief


def test_europe_brief_is_valid():
    assert validate(europe_brief()) == []


def test_arrive_by_before_leave_no_earlier_than_is_rejected():
    brief = replace(
        europe_brief(),
        leave_no_earlier_than=date(2027, 7, 17),
        arrive_by=date(2027, 7, 16),
    )

    assert validate(brief) == [
        '"arrive by" (2027-07-16) is before "leave no earlier than" (2027-07-17)'
    ]


def test_missing_points_limit_for_an_acceptable_cabin_is_rejected():
    brief = europe_brief()
    brief = replace(
        brief,
        points_limits={
            cabin: limit
            for cabin, limit in brief.points_limits.items()
            if cabin is not Cabin.ECONOMY
        },
    )

    assert validate(brief) == [
        "No Points Limit for economy, which these Booking Groups accept: "
        "Ana & Ben, Eli & Fay"
    ]


def test_missing_cash_limit_is_rejected():
    brief = replace(europe_brief(), cash_limit=None)

    assert validate(brief) == ["No Cash Limit"]


def test_empty_booking_group_is_rejected():
    brief = europe_brief()
    groups = list(brief.booking_groups)
    groups[1] = replace(groups[1], travelers=())
    brief = replace(brief, booking_groups=tuple(groups))

    assert validate(brief) == ["Booking Group 2 has no Travelers"]


def test_booking_group_with_no_acceptable_cabins_is_rejected():
    brief = europe_brief()
    groups = list(brief.booking_groups)
    groups[1] = replace(groups[1], acceptable_cabins=())
    brief = replace(brief, booking_groups=tuple(groups))

    assert validate(brief) == [
        "Booking Group 2 (Cleo & Dev) has no Acceptable Cabins"
    ]


def test_booking_group_with_no_card_programs_is_rejected():
    brief = europe_brief()
    groups = list(brief.booking_groups)
    groups[2] = replace(groups[2], card_programs=frozenset())
    brief = replace(brief, booking_groups=tuple(groups))

    assert validate(brief) == ["Booking Group 3 (Eli & Fay) has no card programs"]


def test_brief_with_no_booking_groups_is_rejected():
    brief = replace(europe_brief(), booking_groups=())

    assert validate(brief) == ["No Booking Groups"]


def test_brief_without_owner_id_is_rejected():
    brief = replace(europe_brief(), owner_id="  ")

    assert validate(brief) == ["No owner ID"]


def test_solo_brief_is_valid():
    assert validate(solo_brief()) == []


def test_every_problem_is_reported_at_once():
    brief = replace(
        solo_brief(),
        arrive_by=date(2027, 3, 1),
        cash_limit=None,
    )

    assert validate(brief) == [
        '"arrive by" (2027-03-01) is before "leave no earlier than" (2027-03-02)',
        "No Cash Limit",
    ]


def test_negative_points_limit_is_rejected():
    brief = europe_brief()
    brief = replace(
        brief,
        points_limits={**brief.points_limits, Cabin.ECONOMY: PointsLimit(-5_000)},
    )

    assert validate(brief) == ["Points Limit for economy is negative (-5,000)"]


def test_negative_cash_limit_is_rejected():
    brief = replace(europe_brief(), cash_limit=CashLimit(usd=-100))

    assert validate(brief) == ["Cash Limit is negative (-$100)"]


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (
            {"points_limits": {Cabin.BUSINESS: PointsLimit(90_000, stretch=-1)}},
            "Stretch on the Points Limit for business is negative (-1)",
        ),
        (
            {"cash_limit": CashLimit(usd=400, stretch_usd=-50)},
            "Stretch on the Cash Limit is negative (-$50)",
        ),
        (
            {"arrive_by_stretch_days": -2},
            'Stretch on "arrive by" is negative (-2 days)',
        ),
    ],
)
def test_negative_stretch_is_rejected(change, reason):
    brief = replace(solo_brief(), **change)

    assert validate(brief) == [reason]


def test_traveler_in_two_booking_groups_is_rejected():
    brief = europe_brief()
    groups = list(brief.booking_groups)
    groups[2] = replace(groups[2], travelers=("Eli", "Ana"))
    brief = replace(brief, booking_groups=tuple(groups))

    assert validate(brief) == ["Ana is in more than one Booking Group (1 and 3)"]


def test_traveler_listed_twice_in_one_booking_group_is_rejected():
    brief = europe_brief()
    groups = list(brief.booking_groups)
    groups[0] = replace(groups[0], travelers=("Ana", "Ben", "Ana"))
    brief = replace(brief, booking_groups=tuple(groups))

    assert validate(brief) == ["Ana is listed twice in Booking Group 1"]
