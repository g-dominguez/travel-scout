"""Tests at the grouping seam: a Brief's Proposals and its alert history in,
days, then hubs, then lines out, in the order the tab and the alert
email show them. Flights, times and prices are made up."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from travel_scout.alerts import AlertHistory, decide_alerts
from travel_scout.brief import Cabin, CardProgram
from travel_scout.money import Money
from travel_scout.proposal import (
    GroupChoice,
    PartKind,
    PositioningPart,
    Proposal,
    SeatCount,
    proposal_id,
)
from travel_scout.proposal_days import group_by_day
from travel_scout.transfer_partners import TransferPartner
from travel_scout.trip_cost import CardCost

from briefs import europe_brief, solo_brief

PE, Y = Cabin.PREMIUM_ECONOMY, Cabin.ECONOMY
JUL_17, JUL_18 = date(2027, 7, 17), date(2027, 7, 18)


def usd(amount: str) -> Money:
    return Money(Decimal(amount), "USD")


def proposal(
    origin="NCE",
    on=JUL_18,
    at="10:00",
    flight="XX100",
    cabin=PE,
    points=55_000,
    choices=None,
    positioning=(),
) -> Proposal:
    """A made-up flight to LAX: one Booking Group of four in one cabin."""
    return Proposal(
        origin=origin,
        destination="LAX",
        departs_on=on,
        departs_at=f"{on.isoformat()}T{at}:00",
        flight_numbers=flight,
        choices=choices
        or (
            GroupChoice(
                booking_group="Ana & Ben & Cleo & Dev",
                cabin=cabin,
                program="aeroplan",
                points_per_seat=points,
                taxes_per_seat=usd("80"),
                seats=4,
            ),
        ),
        positioning=positioning,
    )


LOOKING_AT = datetime(2027, 3, 10, 12, 0, tzinfo=UTC)  # when the Planner looks


def days(*proposals, history=None, now=LOOKING_AT, brief=None):
    return group_by_day(proposals, history or AlertHistory(), now, brief or europe_brief())


def test_one_proposal_makes_one_day_with_one_hub_and_one_line():
    [day] = days(proposal())

    assert day.day == JUL_18
    [hub] = day.hubs
    assert hub.city == "Nice"
    assert hub.airports == ("NCE",)
    [line] = hub.lines
    assert line.flight_numbers == "XX100"
    assert line.departs_at == "10:00"


def test_days_come_in_date_order():
    grouped = days(proposal(on=JUL_18), proposal(on=JUL_17, flight="XX200"))

    assert [d.day for d in grouped] == [JUL_17, JUL_18]


def test_heathrow_and_gatwick_are_one_london_hub():
    [day] = days(
        proposal(origin="LHR", flight="XX300"),
        proposal(origin="LGW", flight="XX400"),
    )

    [hub] = day.hubs
    assert hub.city == "London"
    assert hub.airports == ("LGW", "LHR")
    assert {line.flight_numbers for line in hub.lines} == {"XX300", "XX400"}


def hub_order(*proposals) -> list[str]:
    [day] = days(*proposals)
    return [hub.city for hub in day.hubs]


def test_hubs_come_in_order_of_distance_from_the_briefs_origin():
    # From Chicago: Atlanta is nearer than New York, New York than Denver.
    from_chicago = replace(europe_brief(), origin="ORD", origin_reach=None)

    [day] = days(
        proposal(origin="DEN", flight="XX100"),
        proposal(origin="JFK", flight="XX200"),
        proposal(origin="ATL", flight="XX300"),
        brief=from_chicago,
    )

    assert [h.city for h in day.hubs] == ["Atlanta", "New York", "Denver"]


def test_the_hub_with_the_briefs_origin_is_home_and_says_where_the_trip_starts():
    # From Chicago O'Hare; Midway is the same city, so it is home too.
    from_chicago = replace(europe_brief(), origin="ORD", origin_reach=None)

    [day] = days(
        proposal(origin="ATL", flight="XX300"),
        proposal(origin="MDW", flight="XX100"),
        brief=from_chicago,
    )

    assert [(h.city, h.home, h.from_city) for h in day.hubs] == [
        ("Chicago", True, "Chicago"),
        ("Atlanta", False, "Chicago"),
    ]


def test_home_comes_before_a_nearer_hub_in_another_city():
    # From Newark: Teterboro is nearer than JFK, but JFK is New York, home.
    from_newark = replace(europe_brief(), origin="EWR", origin_reach=None)

    [day] = days(
        proposal(origin="TEB", flight="XX300"),
        proposal(origin="JFK", flight="XX100"),
        brief=from_newark,
    )

    assert [h.city for h in day.hubs] == ["New York", "Teterboro"]


def gus(cabin):
    """The solo Brief's one Booking Group: Gus, business first."""
    return (GroupChoice("Gus", cabin, "aeroplan", 70_000, usd("80"), 1),)


def test_hubs_with_the_first_choice_cabin_come_before_nearer_hubs_without_it():
    # Gus wants business. New York is nearer Boston but only has premium economy.
    assert [
        h.city
        for h in days(
            proposal(origin="JFK", flight="XX100", choices=gus(PE)),
            proposal(origin="ORD", flight="XX200", choices=gus(Cabin.BUSINESS)),
            brief=solo_brief(),
        )[0].hubs
    ] == ["Chicago", "New York"]


def test_an_economy_only_brief_orders_hubs_by_distance_alone():
    economy_only = replace(
        solo_brief(),
        booking_groups=(replace(solo_brief().booking_groups[0], acceptable_cabins=(Y,)),),
        points_limits={Y: solo_brief().points_limits[Cabin.BUSINESS]},
    )

    assert [
        h.city
        for h in days(
            proposal(origin="ORD", flight="XX200", choices=gus(Y)),
            proposal(origin="JFK", flight="XX100", choices=gus(Y)),
            brief=economy_only,
        )[0].hubs
    ] == ["New York", "Chicago"]


def test_from_nice_home_comes_first_then_the_nearest_hub():
    # Made-up flights; Zurich is nearer Nice than London is.
    assert hub_order(
        proposal(origin="LHR", flight="XX300"),
        proposal(origin="ZRH", flight="XX500"),
        proposal(origin="NCE", flight="XX100"),
    ) == ["Nice", "Zurich", "London"]


def test_a_hub_the_airport_table_doesnt_know_sorts_last_in_its_tier():
    # "QQQ" is a made-up airport, so its distance from Boston isn't known.
    assert [
        h.city
        for h in days(
            proposal(origin="QQQ", flight="XX900", choices=gus(Cabin.BUSINESS)),
            proposal(origin="ORD", flight="XX200", choices=gus(Cabin.BUSINESS)),
            proposal(origin="JFK", flight="XX100", choices=gus(PE)),
            brief=solo_brief(),
        )[0].hubs
    ] == ["Chicago", "QQQ", "New York"]


def choice(group, cabin, points, seats=2, program="aeroplan", taxes="80"):
    return GroupChoice(
        booking_group=group,
        cabin=cabin,
        program=program,
        points_per_seat=points,
        taxes_per_seat=usd(taxes),
        seats=seats,
    )


def mixed(flight="XX700", pe_points=50_000, y_points=30_000) -> Proposal:
    """Ana & Ben in premium economy, Cleo & Dev in economy."""
    return proposal(
        flight=flight,
        choices=(
            choice("Ana & Ben", PE, pe_points),
            choice("Cleo & Dev", Y, y_points),
        ),
    )


def test_lines_in_a_hub_go_by_cabin_then_points_per_seat():
    [day] = days(
        proposal(flight="ECON", cabin=Y, points=30_000),
        proposal(flight="PE-65K", cabin=PE, points=65_000),
        mixed(flight="MIXED", pe_points=45_000),
        proposal(flight="PE-55K", cabin=PE, points=55_000, at="18:00"),
    )

    [hub] = day.hubs
    assert [line.flight_numbers for line in hub.lines] == [
        "PE-55K",
        "PE-65K",
        "MIXED",
        "ECON",
    ]


def test_a_mixed_cabin_line_shows_each_cabin_with_its_seats_and_points_per_seat():
    [day] = days(mixed(pe_points=50_000, y_points=30_000))

    [line] = day.hubs[0].lines
    assert [(g.booking_group, g.cabin, g.seats, g.points_per_seat) for g in line.groups] == [
        ("Ana & Ben", PE, 2, 50_000),
        ("Cleo & Dev", Y, 2, 30_000),
    ]


def flight_to(hub, on=JUL_18, cost="600"):
    return PositioningPart(
        kind=PartKind.FLIGHT, origin="NCE", destination=hub, on=on, cost=usd(cost)
    )


def train_to(hub, on=JUL_17, cost="240"):
    return PositioningPart(
        kind=PartKind.TRAIN, origin="NCE", destination=hub, on=on, cost=usd(cost)
    )


def night_near(hub, on=JUL_17, cost="200"):
    return PositioningPart(
        kind=PartKind.STAY, origin=hub, destination=hub, on=on, cost=usd(cost), nights=1
    )


def test_positioning_to_the_hub_is_shown_per_person():
    # Four Travelers: $600 of flights for everyone is $150 each.
    [day] = days(proposal(origin="LHR", positioning=(flight_to("LHR", cost="600"),)))

    [hub] = day.hubs
    [step] = hub.getting_there
    assert (step.kind, step.origin, step.destination) == (PartKind.FLIGHT, "NCE", "LHR")
    assert step.cost_per_person == usd("150")
    assert hub.cost_per_person == usd("150")
    assert hub.lines[0].timing == "same day"


def test_a_train_and_a_night_at_the_hub_make_the_line_the_night_before():
    # $240 train + $200 night = $440 for four Travelers.
    [day] = days(
        proposal(origin="MXP", positioning=(train_to("MXP"), night_near("MXP")))
    )

    [hub] = day.hubs
    assert [s.kind for s in hub.getting_there] == [PartKind.TRAIN, PartKind.STAY]
    assert hub.cost_per_person == usd("110")
    assert hub.lines[0].timing == "night before"


def test_positioning_after_the_award_flight_is_not_part_of_getting_to_the_hub():
    onward = PositioningPart(
        kind=PartKind.FLIGHT, origin="LAX", destination="SFO", on=JUL_18, cost=usd("400")
    )
    [day] = days(proposal(origin="LHR", positioning=(flight_to("LHR"), onward)))

    assert [s.destination for s in day.hubs[0].getting_there] == ["LHR"]


def award_flight_to(hub, points=10_000, taxes="20"):
    """A made-up award Positioning flight for the group of four."""
    seats = GroupChoice(
        booking_group="Ana & Ben & Cleo & Dev", cabin=Y, program="aeroplan",
        points_per_seat=points, taxes_per_seat=usd(taxes), seats=4,
    )
    return replace(
        flight_to(hub, cost=str(4 * int(taxes))),
        labels=("award", "separate tickets"), choices=(seats,),
    )


def test_the_award_and_cash_versions_of_a_flight_say_how_the_hop_is_paid():
    in_cash = proposal(origin="LHR", positioning=(flight_to("LHR"),))
    with_points = proposal(origin="LHR", positioning=(award_flight_to("LHR"),))
    alone = proposal(origin="LHR", flight="XX300", positioning=(flight_to("LHR"),))

    [day] = days(in_cash, with_points, alone)

    labels = {line.proposal_id: line.labels for line in day.hubs[0].lines}
    assert labels[proposal_id(in_cash)] == ("cash hop NCE to LHR",)
    assert labels[proposal_id(with_points)] == ("award hop NCE to LHR",)
    assert labels[proposal_id(alone)] == ()


def test_a_line_says_where_its_award_flight_lands_and_how_it_goes_on_from_there():
    # A made-up award flight to JFK, then a separate flight on to LAX with
    # no price found and one that cost $800 for four Travelers.
    onward = PositioningPart(
        kind=PartKind.FLIGHT,
        origin="JFK",
        destination="LAX",
        on=JUL_18,
        cost=None,
        labels=("separate tickets",),
        arrives_at="2027-07-18T21:10:00",
    )
    to_jfk = replace(proposal(origin="FRA"), destination="JFK", positioning=(onward,))
    to_ewr = replace(
        proposal(origin="FRA", flight="XX300"),
        destination="EWR",
        positioning=(replace(onward, origin="EWR", cost=usd("800"), labels=("award",)),),
    )

    [day] = days(to_jfk, to_ewr)

    ewr, jfk = sorted(day.hubs[0].lines, key=lambda line: line.lands_in)
    assert ewr.lands_in == "EWR"
    assert jfk.lands_in == "JFK"
    [step] = jfk.onward
    assert (step.kind, step.origin, step.destination) == (PartKind.FLIGHT, "JFK", "LAX")
    assert step.cost_per_person is None
    assert step.labels == ("separate tickets",)
    assert step.arrives_at == "2027-07-18T21:10:00"
    assert ewr.onward[0].cost_per_person == usd("200")
    assert ewr.onward[0].labels == ("award",)


def test_a_line_whose_award_flight_lands_at_the_destination_has_nothing_onward():
    [day] = days(proposal(origin="FRA"))

    [line] = day.hubs[0].lines
    assert line.lands_in == "LAX"
    assert line.onward == ()


def test_a_proposal_with_no_positioning_has_nothing_to_get_there_and_no_cost():
    [day] = days(proposal(origin="NCE"))

    [hub] = day.hubs
    assert hub.getting_there == ()
    assert hub.cost_per_person is None
    assert hub.lines[0].timing == "same day"


def test_a_line_carries_what_the_tab_and_email_show_and_the_id_to_open_it():
    p = replace(
        proposal(origin="LHR"),
        stops=1,
        connections=("JFK",),
        arrives_at="2027-07-18T19:40:00",
        labels=("stretched",),
    )

    [day] = days(p)

    [line] = day.hubs[0].lines
    assert line.proposal_id == proposal_id(p)
    assert (line.stops, line.connections) == (1, ("JFK",))
    assert line.arrives_at == "2027-07-18T19:40:00"
    assert line.labels == ("stretched",)
    [group] = line.groups
    assert (group.program, group.taxes_per_seat) == ("aeroplan", usd("80"))


def test_a_hub_shows_its_best_points_per_seat_in_each_cabin():
    [day] = days(
        proposal(flight="PE-65K", points=65_000),
        proposal(flight="PE-55K", points=55_000),
        mixed(flight="MIXED", pe_points=58_000, y_points=31_000),
        proposal(flight="ECON", cabin=Y, points=33_000),
    )

    [hub] = day.hubs
    assert [(b.cabin, b.points_per_seat) for b in hub.best] == [(PE, 55_000), (Y, 31_000)]


# --- Change labels: what the last alert email said about each flight --------

MONDAY = datetime(2027, 2, 1, 12, tzinfo=UTC)


def alerted(proposals, history=None, hours=0) -> AlertHistory:
    """The history after an alert run over these Proposals."""
    return decide_alerts(
        europe_brief(),
        proposals,
        history or AlertHistory(),
        now=MONDAY + timedelta(hours=hours),
        to="planner@example.com",
        thread_link="https://travel-scout.example/briefs/brief-1",
    ).history


def only_line(proposals, history):
    [day] = days(*proposals, history=history)
    [hub] = day.hubs
    [line] = hub.lines
    return hub, line


def test_a_flight_the_last_alert_called_new_is_labeled_new():
    p = proposal()

    hub, line = only_line([p], alerted([p]))

    assert line.change == "New"
    assert (len(hub.lines), hub.new_lines) == (1, 1)


def test_a_price_drop_is_labeled_with_the_points_per_seat_before_it():
    first = alerted([mixed(pe_points=55_000, y_points=32_000)])
    dropped = mixed(pe_points=50_000, y_points=32_000)

    _, line = only_line([dropped], alerted([dropped], first, hours=4))

    assert line.change == "price dropped"
    assert [(g.points_per_seat, g.was_points_per_seat) for g in line.groups] == [
        (50_000, 55_000),
        (32_000, 32_000),
    ]


def test_a_flight_that_left_the_list_and_came_back_is_labeled_back():
    p = proposal()
    gone = alerted([], alerted([p]), hours=4)

    _, line = only_line([p], alerted([p], gone, hours=8))

    assert line.change == "back in availability"


def test_a_flight_whose_seats_ran_low_is_labeled_so():
    # Four Travelers: 9 seats left is plenty, 4 leaves none to spare.
    plenty = replace(proposal(), seats=(SeatCount(PE, "aeroplan", left=9, needed=4),))
    low = replace(plenty, seats=(SeatCount(PE, "aeroplan", left=4, needed=4),))

    _, line = only_line([low], alerted([low], alerted([plenty]), hours=4))

    assert line.change == "seats running low"


def test_a_flight_the_latest_alert_email_left_out_has_no_label():
    old, newer = proposal(flight="XX100"), proposal(flight="XX200", at="12:00")
    history = alerted([old, newer], alerted([old]), hours=4)

    [day] = days(old, newer, history=history)

    labels = {line.flight_numbers: line.change for line in day.hubs[0].lines}
    assert labels == {"XX100": None, "XX200": "New"}


def test_a_run_that_sends_no_alert_email_keeps_the_last_emails_labels():
    p = proposal()
    quiet = alerted([p], alerted([p]), hours=4)

    _, line = only_line([p], quiet)

    assert line.change == "New"


def test_each_line_carries_its_whole_trip_cost_as_of_when_the_planner_looks():
    seen = LOOKING_AT - timedelta(days=5)
    award = GroupChoice(
        booking_group="Ana & Ben & Cleo & Dev",
        cabin=PE,
        program="aeroplan",
        points_per_seat=50_000,
        taxes_per_seat=usd("80"),
        seats=4,
        transfers=(
            TransferPartner(CardProgram.AMEX, "aeroplan"),
            TransferPartner(CardProgram.CAPITAL_ONE, "aeroplan", 5, 4),
        ),
        last_seen=seen,
    )
    night = PositioningPart(
        kind=PartKind.STAY, origin="LHR", destination="LHR", on=JUL_17,
        cost=usd("500"), nights=1,
    )
    train = PositioningPart(
        kind=PartKind.TRAIN, origin="NCE", destination="LHR", on=JUL_17, cost=usd("600"),
    )

    [day] = days(proposal(origin="LHR", choices=(award,), positioning=(train, night)))
    [line] = day.hubs[0].lines

    assert line.cost.card_points[0].cards == (
        CardCost(CardProgram.AMEX, 200_000),
        CardCost(CardProgram.CAPITAL_ONE, 250_000),
    )
    assert line.cost.best_card_points == 200_000
    assert line.cost.cash_usd == Decimal("920")  # $320 taxes + $600 train, not the night
    assert line.cost.nights == 1
    assert [old.last_seen for old in line.cost.old_prices] == [seen]
