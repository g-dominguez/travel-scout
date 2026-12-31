"""Positioning, tested at the Engine seam: fake award source, fake Positioning
prices and a fake model. Every seat, fare, stay and train price here is made up."""

import json
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from travel_scout.engine import Engine
from travel_scout.fakes import (
    FakeAwardSource,
    FakeClock,
    FakeMailer,
    FakeModel,
    FakePositioningPrices,
    FakeSpendMeter,
    InMemoryStorage,
)
from travel_scout.money import Money
from travel_scout.ports import AwardSearch, AwardSeat, Fare, FoundSeats, Price
from travel_scout.alert_history import flight_key
from travel_scout.proposal import PartKind, proposal_id
from travel_scout.transfer_partners import TransferPartner, TransferPartnerList

from briefs import PE, Y, europe_brief
from travel_scout.brief import BriefHistory, CardProgram
from travel_scout.chat import Thread

CHASE, AMEX, CAPITAL_ONE = CardProgram.CHASE, CardProgram.AMEX, CardProgram.CAPITAL_ONE
NOW = datetime(2027, 2, 1, 12, tzinfo=timezone.utc)
GOOGLE = "https://www.google.com/travel/flights?made-up"
BOOKING = "https://www.booking.com/hotel/it/made-up.html"
PARTNERS = TransferPartnerList(
    partners=(
        TransferPartner(AMEX, "aeroplan"),
        TransferPartner(CAPITAL_ONE, "aeroplan"),
        TransferPartner(CHASE, "united"),
    ),
    last_checked=date(2027, 1, 15),
)


def usd(amount: str) -> Money:
    return Money(Decimal(amount), "USD")


def award(**changes) -> list[AwardSeat]:
    """A made-up award flight with premium economy and economy seats, so all
    three Europe couples fit. Nice to New York by default."""
    values = dict(
        program="aeroplan",
        origin="NCE",
        destination="JFK",
        departs_on=date(2027, 7, 18),
        cabin=PE,
        points_per_seat=55_000,
        taxes_per_seat=usd("100"),
        seats_left=9,
        departs_at="2027-07-18T10:00:00",
        arrives_at="2027-07-18T14:00:00",
        flight_numbers="XX100",
    )
    values |= changes
    economy = values | dict(cabin=Y, points_per_seat=30_000)
    return [AwardSeat(**values), AwardSeat(**economy)]


def fare(usd_total: str, departs: str, arrives: str, numbers="YY1") -> Fare:
    return Fare(Price(Decimal(usd_total), GOOGLE), departs, arrives, numbers)


def picks(*proposals) -> str:
    """The model's reply: which Positioning to price for each Proposal."""
    return json.dumps({"proposals": list(proposals)})


class World:
    def __init__(
        self, seats, prices=None, replies=(), award_source=None, brief=None,
        in_a_thread=False, **engine,
    ):
        self.award_source = award_source or FakeAwardSource(seats)
        self.prices = prices or FakePositioningPrices()
        self.model = FakeModel(list(replies))
        self.clock = FakeClock(NOW)
        self.storage = InMemoryStorage()
        self.mailer = FakeMailer()
        self.engine = Engine(
            award_source=self.award_source,
            positioning_prices=self.prices,
            model=self.model,
            mailer=self.mailer,
            clock=self.clock,
            storage=self.storage,
            spend_meter=FakeSpendMeter(),
            planner_email="planner@example.com",
            app_url="https://travel-scout.example",
            # Rounds here stand for later runs; when an identical search
            # may repeat is tested in test_search_runner and test_search_picks.
            repeat_interval=timedelta(0),
            **engine,
        )
        self.engine.keep_transfer_partners(PARTNERS)
        brief = brief or europe_brief()
        if in_a_thread:  # as the Chat stores it, so the thread view can be read
            self.brief_id = self.storage.add_thread(
                Thread(owner_id=brief.owner_id, messages=(), card_version=1)
            )
            self.storage.save_brief(self.brief_id, BriefHistory(brief))
        else:
            self.brief_id = self.engine.draft(brief)
        self.engine.approve(self.brief_id, version=1)
        # The Plan step picks award searches across the Reach; here the seats
        # it would have found are saved as found.
        self.found(seats)

    def found(self, seats):
        """Seats as one search over the Brief's dates last found them."""
        search = AwardSearch(
            "ANY", "ANY", date(2027, 1, 1), date(2027, 12, 31), frozenset({PE, Y})
        )
        self.storage.save_found_seats(
            self.brief_id, FoundSeats(search, self.clock.now(), tuple(seats))
        )

    def run(self):
        self.engine.build_proposals()
        return self.engine.proposals(self.brief_id)


def test_a_cash_fare_from_the_arrival_airport_is_priced_with_its_source():
    prices = FakePositioningPrices(
        fares={("JFK", "LAX", date(2027, 7, 18)): [
            fare("1200", "2027-07-18T19:30:00", "2027-07-18T22:45:00"),
        ]}
    )
    world = World(
        award(),
        prices,
        replies=[picks({"proposal": 1, "end": {"by": "flight", "on": "2027-07-18"}})],
    )

    [proposal] = world.run()

    [part] = proposal.positioning
    assert part.kind == PartKind.FLIGHT
    assert (part.origin, part.destination, part.on) == ("JFK", "LAX", date(2027, 7, 18))
    assert part.cost == usd("1200")
    assert part.sources == (GOOGLE,)
    assert "separate tickets" in part.labels
    # Taxes 6 x $100 plus the fare
    assert proposal.cash == usd("1800")


JULY_18, JULY_17, JULY_19 = date(2027, 7, 18), date(2027, 7, 17), date(2027, 7, 19)


def end_by_flight(on="2027-07-18") -> str:
    return picks({"proposal": 1, "end": {"by": "flight", "on": on}})


def test_a_separate_ticket_flight_leaving_less_than_4_hours_after_landing_is_not_used():
    # The award flight lands at JFK at 14:00.
    prices = FakePositioningPrices(fares={("JFK", "LAX", JULY_18): [
        fare("700", "2027-07-18T17:59:00", "2027-07-18T21:00:00", "YY1"),
        fare("950", "2027-07-18T18:00:00", "2027-07-18T21:15:00", "YY2"),
    ]})
    world = World(award(), prices, replies=[end_by_flight()])

    [proposal] = world.run()

    [part] = proposal.positioning
    assert part.flight_numbers == "YY2"
    assert part.cost == usd("950")
    assert "separate tickets" in proposal.labels


def test_with_no_flight_4_hours_after_landing_the_next_day_is_flown_and_the_night_priced():
    prices = FakePositioningPrices(
        fares={
            ("JFK", "LAX", JULY_18): [fare("700", "2027-07-18T15:00:00", "2027-07-18T18:00:00")],
            ("JFK", "LAX", JULY_19): [fare("650", "2027-07-19T09:00:00", "2027-07-19T12:00:00")],
        },
        stays={("JFK", JULY_18, 1): Price(Decimal("540"), BOOKING)},
    )
    world = World(award(), prices, replies=[end_by_flight()])

    [proposal] = world.run()

    stay, flight = proposal.positioning
    assert (stay.kind, stay.origin, stay.on, stay.nights) == (PartKind.STAY, "JFK", JULY_18, 1)
    assert stay.cost == usd("540")
    assert stay.sources == (BOOKING,)
    assert (flight.on, flight.cost) == (JULY_19, usd("650"))
    assert proposal.cash == usd("1790")  # 600 taxes + 540 + 650


def test_without_a_landing_time_a_same_day_flight_cannot_be_shown_to_fit():
    prices = FakePositioningPrices(
        fares={
            ("JFK", "LAX", JULY_18): [fare("700", "2027-07-18T23:00:00", "2027-07-19T02:00:00")],
            ("JFK", "LAX", JULY_19): [fare("650", "2027-07-19T09:00:00", "2027-07-19T12:00:00")],
        },
        stays={("JFK", JULY_18, 1): Price(Decimal("540"), BOOKING)},
    )
    world = World(award(arrives_at=None), prices, replies=[end_by_flight()])

    [proposal] = world.run()

    assert [p.on for p in proposal.positioning] == [JULY_18, JULY_19]
    assert proposal.positioning[0].nights == 1


def test_a_flight_to_the_award_flight_on_its_day_lands_at_least_4_hours_before_it_leaves():
    # Rome to New York leaves at 10:00 on 18 July.
    prices = FakePositioningPrices(fares={("NCE", "FCO", JULY_18): [
        fare("300", "2027-07-18T05:00:00", "2027-07-18T06:01:00", "YY1"),
        fare("420", "2027-07-18T04:00:00", "2027-07-18T06:00:00", "YY2"),
    ]})
    world = World(
        award(origin="FCO", destination="LAX"),
        prices,
        replies=[picks({"proposal": 1, "start": {"by": "flight", "on": "2027-07-18"}})],
    )

    [proposal] = world.run()

    [part] = proposal.positioning
    assert (part.origin, part.destination, part.flight_numbers) == ("NCE", "FCO", "YY2")
    assert part.cost == usd("420")


def test_a_train_the_day_before_is_an_estimate_with_sources_plus_an_extra_night():
    trains = {("Nice", "Rome"): Price(
        Decimal("95"), "https://example.test/trains-1", is_estimate=True,
        other_sources=("https://example.test/trains-2",),
    )}
    stays = {("FCO", JULY_17, 1): Price(Decimal("610"), BOOKING)}
    world = World(
        award(origin="FCO", destination="LAX"),
        FakePositioningPrices(trains=trains, stays=stays),
        replies=[picks({"proposal": 1, "start": {
            "by": "train", "on": "2027-07-17", "from": "Nice", "to": "Rome"}})],
    )

    [proposal] = world.run()

    train, stay = proposal.positioning
    assert (train.kind, train.origin, train.destination, train.on) == (
        PartKind.TRAIN, "NCE", "FCO", JULY_17)
    assert train.cost == usd("570")  # 6 x $95
    assert "estimate" in train.labels
    assert train.sources == ("https://example.test/trains-1", "https://example.test/trains-2")
    assert (stay.kind, stay.nights, stay.cost) == (PartKind.STAY, 1, usd("610"))


def award_to_lax(points_per_seat=12_500, taxes="6") -> list[AwardSeat]:
    """A made-up award flight from JFK on to LAX on July 18, after the
    award flight to New York lands."""
    return award(
        origin="JFK", destination="LAX", flight_numbers="XX9",
        departs_at="2027-07-18T19:00:00", arrives_at="2027-07-18T22:00:00",
        points_per_seat=points_per_seat, taxes_per_seat=usd(taxes),
    )


def cash_to_lax(usd_total: str) -> FakePositioningPrices:
    return FakePositioningPrices(fares={("JFK", "LAX", JULY_18): [
        fare(usd_total, "2027-07-18T19:00:00", "2027-07-18T22:00:00")]})


def test_a_cash_fare_and_an_award_on_the_same_day_make_one_proposal_each():
    world = World(
        award(), cash_to_lax("700"), replies=[end_by_flight()],
        award_source=FakeAwardSource(award_to_lax()),
    )

    proposals = world.run()

    by_kind = {("award" in p.positioning[0].labels): p for p in proposals}
    assert len(proposals) == 2 and set(by_kind) == {True, False}
    paid_with_points, paid_in_cash = by_kind[True], by_kind[False]
    leg = paid_with_points.positioning[0]
    assert "separate tickets" in leg.labels and leg.flight_numbers == "XX9"
    assert leg.cost == usd("36")  # 6 x $6 taxes
    # 4 x 55,000 + 2 x 30,000 on the award flight, 4 x 12,500 + 2 x 30,000 to LAX
    assert leg.points == 110_000
    assert (paid_with_points.points, paid_with_points.cash) == (390_000, usd("636"))
    assert (paid_in_cash.points, paid_in_cash.cash) == (280_000, usd("1300"))
    [search] = world.engine.search_record(world.brief_id)
    assert search.search.route == "JFK to LAX"
    assert search.search.first_date == search.search.last_date == JULY_18


def test_an_award_hop_costing_more_points_and_more_cash_is_dropped():
    world = World(
        award(), cash_to_lax("700"), replies=[end_by_flight()],
        award_source=FakeAwardSource(award_to_lax(taxes="200")),
    )

    [proposal] = world.run()

    [leg] = proposal.positioning
    assert "award" not in leg.labels
    assert proposal.cash == usd("1300")


def test_with_only_an_award_hop_there_is_one_proposal():
    world = World(
        award(), FakePositioningPrices(), replies=[end_by_flight()],
        award_source=FakeAwardSource(award_to_lax()),
    )

    [proposal] = world.run()

    [leg] = proposal.positioning
    assert "award" in leg.labels


def test_the_award_and_cash_versions_have_their_own_id_and_flight_key():
    world = World(
        award(), cash_to_lax("700"), replies=[end_by_flight()],
        award_source=FakeAwardSource(award_to_lax()),
    )

    first, second = world.run()

    assert proposal_id(first) != proposal_id(second)
    assert flight_key(first) != flight_key(second)


def test_opening_the_award_hop_version_rechecks_its_seats_and_keeps_the_hop():
    world = World(
        award(), cash_to_lax("700"), replies=[end_by_flight()],
        award_source=FakeAwardSource(award() + award_to_lax()),
    )
    [paid_with_points] = [p for p in world.run() if "award" in p.positioning[0].labels]

    opened = world.engine.open_proposal(world.brief_id, proposal_id(paid_with_points))

    assert opened.note == "Seats rechecked just now, using 1 of this Brief's calls today."
    assert opened.proposal.proposal_id == proposal_id(paid_with_points)


def both_ends_paid_either_way(start_award_taxes: str) -> World:
    """A made-up award flight Rome to New York, with a cash fare and an
    award both on the way from Nice to Rome and on from New York to LAX."""
    to_rome = award(
        origin="NCE", destination="FCO", flight_numbers="XX7",
        departs_at="2027-07-18T04:00:00", arrives_at="2027-07-18T05:30:00",
        points_per_seat=7_500, taxes_per_seat=usd(start_award_taxes),
    )
    prices = FakePositioningPrices(fares={
        ("NCE", "FCO", JULY_18): [fare("300", "2027-07-18T04:00:00", "2027-07-18T05:30:00")],
        ("JFK", "LAX", JULY_18): [fare("700", "2027-07-18T19:00:00", "2027-07-18T22:00:00")],
    })
    flight = {"by": "flight", "on": "2027-07-18"}
    return World(
        award(origin="FCO"), prices,
        replies=[picks({"proposal": 1, "start": flight, "end": flight})],
        award_source=FakeAwardSource(to_rome + award_to_lax()),
    )


def paid(proposal) -> tuple[str, ...]:
    return tuple(
        "award" if "award" in part.labels else "cash"
        for part in proposal.positioning
        if part.kind == PartKind.FLIGHT
    )


def test_with_both_ends_paid_either_way_there_are_four_versions():
    world = both_ends_paid_either_way(start_award_taxes="5")

    proposals = world.run()

    assert sorted(paid(p) for p in proposals) == [
        ("award", "award"), ("award", "cash"), ("cash", "award"), ("cash", "cash"),
    ]
    assert len({proposal_id(p) for p in proposals}) == 4
    assert len({flight_key(p) for p in proposals}) == 4


def test_with_both_ends_split_a_version_beaten_on_points_and_cash_is_dropped():
    # The award to Rome costs 6 x $60 in taxes, more than the $300 fare.
    world = both_ends_paid_either_way(start_award_taxes="60")

    proposals = world.run()

    assert sorted(paid(p) for p in proposals) == [("cash", "award"), ("cash", "cash")]


def test_an_award_hop_skipped_for_the_call_budget_leaves_the_cash_version(caplog):
    world = World(
        award(), cash_to_lax("700"), replies=[end_by_flight()],
        award_source=FakeAwardSource(award_to_lax()), leg_calls_a_day=0,
    )

    [proposal] = world.run()

    assert paid(proposal) == ("cash",)
    [summary] = [line for line in warnings(caplog) if "incomplete" in line]
    assert "leg lookups skipped for the call budget" in summary


def test_a_proposal_without_positioning_keeps_its_id_and_flight_key():
    world = World(award(destination="LAX"), replies=[])

    [proposal] = world.run()

    # As before Positioning flights were told apart by how they are paid.
    assert proposal_id(proposal) == "444d9b3dfa5a"
    assert flight_key(proposal) == ("NCE", "LAX", JULY_18, "XX100", "2027-07-18T10:00:00")


def test_an_award_positioning_flight_is_not_searched_once_the_calls_are_spent():
    world = World(award(), FakePositioningPrices(), replies=[end_by_flight()])
    used = world.engine.call_share(world.brief_id).calls_a_day
    for _ in range(used):
        world.engine.run_due_searches()
    world.found(award())

    world.run()

    assert len(world.engine.search_record(world.brief_id)) == used


def test_no_price_found_leaves_the_cash_limit_status_unknown():
    world = World(award(), FakePositioningPrices(), replies=[end_by_flight()])

    [proposal] = world.run()

    [part] = proposal.positioning
    assert part.cost is None
    assert proposal.cash is None
    assert proposal.cash_limit_status == (
        "unknown: no price found for JFK to LAX flight on Sun 18 Jul 2027"
    )


def test_a_failed_price_lookup_says_so_instead_of_no_price_found():
    prices = FakePositioningPrices()
    prices.failing = True
    world = World(award(), prices, replies=[end_by_flight()])

    [proposal] = world.run()

    [part] = proposal.positioning
    assert part.cost is None
    assert part.text.endswith(": price lookup failed")
    assert proposal.cash_limit_status == (
        "unknown: price lookup failed for JFK to LAX flight on Sun 18 Jul 2027"
    )


def test_the_model_is_not_called_and_nothing_repriced_when_results_have_not_changed():
    prices = FakePositioningPrices(fares={("JFK", "LAX", JULY_18): [
        fare("950", "2027-07-18T19:00:00", "2027-07-18T22:00:00")]})
    world = World(award(), prices, replies=[end_by_flight()])
    world.run()
    calls = len(prices.calls)

    [proposal] = world.run()

    assert len(world.model.prompts) == 1
    assert len(prices.calls) == calls
    assert proposal.positioning[0].cost == usd("950")


def test_a_newer_last_seen_alone_is_shown_without_a_model_call_or_repricing():
    seen_then = datetime(2027, 2, 1, 9, tzinfo=timezone.utc)
    seen_now = datetime(2027, 2, 1, 11, tzinfo=timezone.utc)
    prices = FakePositioningPrices(fares={("JFK", "LAX", JULY_18): [
        fare("950", "2027-07-18T19:00:00", "2027-07-18T22:00:00")]})
    world = World(award(last_seen=seen_then), prices, replies=[end_by_flight()])
    world.run()
    calls = len(prices.calls)

    world.found(award(last_seen=seen_now))
    [proposal] = world.run()

    assert len(world.model.prompts) == 1
    assert len(prices.calls) == calls
    assert {c.last_seen for c in proposal.choices} == {seen_now}
    assert proposal.positioning[0].cost == usd("950")


def test_positioning_is_priced_only_for_proposals_that_make_the_list():
    # Nice to LAX needs no Positioning and beats Nice to JFK on points and
    # taxes, so Nice to JFK is dropped before anything is priced.
    seats = award(destination="LAX", flight_numbers="XX1") + award(
        flight_numbers="XX2", points_per_seat=58_000, taxes_per_seat=usd("120"))
    prices = FakePositioningPrices()
    world = World(seats, prices)

    [proposal] = world.run()

    assert proposal.flight_numbers == "XX1"
    assert proposal.positioning == ()
    assert world.model.prompts == []
    assert prices.calls == []


def test_a_proposal_beaten_once_positioning_is_priced_is_dropped():
    # Before Positioning is priced, Rome to LAX and Milan to LAX can't be
    # compared. Once it is, Rome costs fewer points and less cash overall.
    seats = award(
        origin="FCO", destination="LAX", flight_numbers="XX2", taxes_per_seat=usd("90")
    ) + award(
        origin="MXP", destination="LAX", flight_numbers="XX3",
        points_per_seat=56_000, taxes_per_seat=usd("80"),
    )
    prices = FakePositioningPrices(fares={
        ("NCE", "FCO", JULY_18): [fare("100", "2027-07-18T05:00:00", "2027-07-18T06:00:00")],
        ("NCE", "MXP", JULY_18): [fare("900", "2027-07-18T05:00:00", "2027-07-18T06:00:00")],
    })
    start = {"by": "flight", "on": "2027-07-18"}
    world = World(seats, prices, replies=[picks(
        {"proposal": 1, "start": start}, {"proposal": 2, "start": start})])

    proposals = world.run()

    assert [p.flight_numbers for p in proposals] == ["XX2"]
    assert proposals[0].cash == usd("640")  # 6 x $90 + $100


def test_a_pick_outside_the_days_allowed_is_replaced_by_flying_on_the_award_day():
    prices = FakePositioningPrices(fares={("JFK", "LAX", JULY_18): [
        fare("950", "2027-07-18T19:00:00", "2027-07-18T22:00:00")]})
    # "arrive by" is 19 July: the 21st is too late.
    world = World(award(), prices, replies=[end_by_flight(on="2027-07-21")])

    [proposal] = world.run()

    [part] = proposal.positioning
    assert (part.on, part.cost) == (JULY_18, usd("950"))


def test_a_reply_that_is_not_json_falls_back_to_flying_on_the_award_day():
    prices = FakePositioningPrices(fares={("JFK", "LAX", JULY_18): [
        fare("950", "2027-07-18T19:00:00", "2027-07-18T22:00:00")]})
    world = World(award(), prices, replies=["Fly, I think."])

    [proposal] = world.run()

    assert proposal.positioning[0].cost == usd("950")


def test_the_prompt_says_which_ends_need_positioning_and_the_days_allowed():
    world = World(award(), FakePositioningPrices(), replies=[end_by_flight()])

    world.run()

    [prompt] = world.model.prompts
    assert "end: JFK to LAX, travel between 2027-07-18 and 2027-07-19" in prompt
    assert "start:" not in prompt


# --- Saved prices -------------------------------------------------------------


def rebuild_with_new_seats(world, seats):
    """New award results, so Proposals are rebuilt and the model asked again."""
    world.found(seats)
    return world.run()


def fare_calls(prices) -> int:
    return len([c for c in prices.calls if c[0] == "flight_fares"])


def test_fares_are_reused_for_24_hours():
    prices = FakePositioningPrices(fares={("JFK", "LAX", JULY_18): [
        fare("950", "2027-07-18T19:00:00", "2027-07-18T22:00:00")]})
    world = World(award(), prices, replies=[end_by_flight()] * 3)
    world.run()

    world.clock.advance(timedelta(hours=23, minutes=59))
    rebuild_with_new_seats(world, award(points_per_seat=54_000))
    assert fare_calls(prices) == 1

    world.clock.advance(timedelta(minutes=1))
    rebuild_with_new_seats(world, award(points_per_seat=53_000))
    assert fare_calls(prices) == 2


def test_a_fare_lookup_that_found_nothing_is_reused_for_only_6_hours():
    prices = FakePositioningPrices()
    world = World(award(), prices, replies=[end_by_flight()] * 3)
    world.run()
    calls = fare_calls(prices)

    world.clock.advance(timedelta(hours=5, minutes=59))
    rebuild_with_new_seats(world, award(points_per_seat=54_000))
    assert fare_calls(prices) == calls

    world.clock.advance(timedelta(minutes=1))
    rebuild_with_new_seats(world, award(points_per_seat=53_000))
    assert fare_calls(prices) == 2 * calls


def test_stays_are_reused_for_24_hours():
    prices = FakePositioningPrices(stays={("JFK", JULY_18, 1): Price(Decimal("540"), BOOKING)})
    world = World(award(), prices, replies=[end_by_flight(on="2027-07-19")] * 3)
    world.run()
    stays = lambda: len([c for c in prices.calls if c[0] == "stay"])

    world.clock.advance(timedelta(hours=23))
    rebuild_with_new_seats(world, award(points_per_seat=54_000))
    assert stays() == 1

    world.clock.advance(timedelta(hours=1))
    rebuild_with_new_seats(world, award(points_per_seat=53_000))
    assert stays() == 2


def test_train_estimates_are_reused_for_7_days():
    trains = {("New York", "Los Angeles"): Price(
        Decimal("300"), "https://example.test/trains", is_estimate=True)}
    reply = picks({"proposal": 1, "end": {
        "by": "train", "on": "2027-07-18", "from": "New York", "to": "Los Angeles"}})
    prices = FakePositioningPrices(trains=trains)
    world = World(award(), prices, replies=[reply] * 3)
    world.run()
    estimates = lambda: len([c for c in prices.calls if c[0] == "train_estimate"])

    world.clock.advance(timedelta(days=6, hours=23))
    rebuild_with_new_seats(world, award(points_per_seat=54_000))
    assert estimates() == 1

    world.clock.advance(timedelta(hours=1))
    rebuild_with_new_seats(world, award(points_per_seat=53_000))
    assert estimates() == 2


def test_a_failed_price_call_is_not_saved():
    prices = FakePositioningPrices(fares={("JFK", "LAX", JULY_18): [
        fare("950", "2027-07-18T19:00:00", "2027-07-18T22:00:00")]})
    prices.failing = True
    world = World(award(), prices, replies=[end_by_flight()] * 2)
    world.run()

    prices.failing = False
    [proposal] = rebuild_with_new_seats(world, award(points_per_seat=54_000))

    assert proposal.positioning[0].cost == usd("950")


def test_after_a_failed_price_call_the_next_build_prices_again_with_the_same_seats():
    prices = FakePositioningPrices(fares={("JFK", "LAX", JULY_18): [
        fare("950", "2027-07-18T19:00:00", "2027-07-18T22:00:00")]})
    prices.failing = True
    world = World(award(), prices, replies=[end_by_flight()] * 2)
    world.run()

    prices.failing = False
    [proposal] = world.run()

    assert proposal.positioning[0].cost == usd("950")


def test_a_failed_price_lookup_is_not_tried_again_in_the_same_build():
    prices = FakePositioningPrices()
    prices.failing = True
    world = World(two_flights_to_new_york(), prices, replies=[both_end_by_flight()])

    world.run()

    lookups = [c for c in prices.calls if c[:4] == ("flight_fares", "JFK", "LAX", JULY_18)]
    assert len(lookups) == 1


def test_a_price_lookup_that_failed_in_one_build_is_tried_in_the_next():
    prices = FakePositioningPrices()
    prices.failing = True
    world = World(award(), prices, replies=[end_by_flight()] * 2)
    world.run()

    world.run()

    lookups = [c for c in prices.calls if c[:4] == ("flight_fares", "JFK", "LAX", JULY_18)]
    assert len(lookups) == 2


def test_once_calls_are_back_the_next_build_tries_the_award_positioning_it_skipped():
    seats = award() + award(
        origin="JFK", destination="LAX", flight_numbers="XX9", points_per_seat=40_000,
        departs_at="2027-07-18T19:00:00", arrives_at="2027-07-18T22:00:00",
    )
    world = World(seats, FakePositioningPrices(), replies=[end_by_flight()] * 2)
    world.found(award())
    used = world.engine.call_share(world.brief_id).calls_a_day
    for _ in range(used):
        world.engine.run_due_searches()
    world.found(award())
    world.run()
    world.clock.advance(timedelta(days=1))

    [proposal] = world.run()

    assert "award" in proposal.positioning[0].labels


def test_a_rome_to_new_york_proposal_shows_each_part_of_the_journey_with_cost_and_source():
    trains = {("Nice", "Rome"): Price(
        Decimal("95"), "https://example.test/trains-1", is_estimate=True,
        other_sources=("https://example.test/trains-2",),
    )}
    stays = {("FCO", JULY_17, 1): Price(Decimal("610"), BOOKING)}
    fares = {("JFK", "LAX", JULY_18): [
        fare("1100", "2027-07-18T16:00:00", "2027-07-18T19:15:00", "YY1"),  # too soon
        fare("1200", "2027-07-18T19:30:00", "2027-07-18T22:45:00", "YY2"),
    ]}
    world = World(
        award(origin="FCO", destination="JFK"),
        FakePositioningPrices(fares=fares, stays=stays, trains=trains),
        replies=[picks({
            "proposal": 1,
            "start": {"by": "train", "on": "2027-07-17", "from": "Nice", "to": "Rome"},
            "end": {"by": "flight", "on": "2027-07-18"},
        })],
    )

    [proposal] = world.run()

    assert proposal.cash_lines == (
        "Award taxes and fees: $600",
        "NCE to FCO train on Sat 17 Jul 2027, estimate: $570 "
        "(source: https://example.test/trains-1, https://example.test/trains-2)",
        f"1 extra night near FCO from Sat 17 Jul 2027: $610 (source: {BOOKING})",
        f"JFK to LAX flight on Sun 18 Jul 2027, separate tickets: $1,200 (source: {GOOGLE})",
    )
    # $600 + $570 + $610 + $1,200 = $2,980 against a Cash Limit of $2,500
    assert proposal.cash == usd("2980")
    assert proposal.cash_limit_status == "about $480 over"
    assert "over Cash Limit" in proposal.labels
    assert "separate tickets" in proposal.labels


def test_positioning_after_arrive_by_but_within_its_stretch_is_labeled_stretched():
    prices = FakePositioningPrices(fares={("JFK", "LAX", date(2027, 7, 20)): [
        fare("650", "2027-07-20T09:00:00", "2027-07-20T12:00:00")]})
    world = World(
        award(), prices, replies=[end_by_flight(on="2027-07-20")],
        brief=replace(europe_brief(), arrive_by_stretch_days=1),
    )

    [proposal] = world.run()

    assert proposal.positioning[-1].on == date(2027, 7, 20)
    assert "stretched" in proposal.labels


def test_when_the_model_call_fails_positioning_is_flown_on_the_award_day(caplog):
    prices = FakePositioningPrices(fares={("JFK", "LAX", JULY_18): [
        fare("950", "2027-07-18T19:00:00", "2027-07-18T22:00:00")]})
    world = World(award(), prices)
    world.model.failing = True

    [proposal] = world.run()

    assert proposal.positioning[0].cost == usd("950")
    assert "made-up outage" in caplog.text


def test_after_a_failed_model_call_the_next_build_asks_again():
    prices = FakePositioningPrices(fares={("JFK", "LAX", JULY_18): [
        fare("950", "2027-07-18T19:00:00", "2027-07-18T22:00:00")]})
    world = World(award(), prices, replies=[end_by_flight()])
    world.model.failing = True
    world.run()

    world.model.failing = False
    world.run()

    assert len(world.model.prompts) == 2


def test_the_copy_for_the_group_lists_the_positioning_in_travel_order():
    stays = {("FCO", JULY_17, 1): Price(Decimal("610"), BOOKING)}
    trains = {("Nice", "Rome"): Price(Decimal("95"), "https://example.test/trains-1", is_estimate=True)}
    fares = {("JFK", "LAX", JULY_18): [
        fare("1200", "2027-07-18T19:30:00", "2027-07-18T22:45:00", "YY2"),
    ]}
    world = World(
        award(origin="FCO", destination="JFK"),
        FakePositioningPrices(fares=fares, stays=stays, trains=trains),
        replies=[picks({
            "proposal": 1,
            "start": {"by": "train", "on": "2027-07-17", "from": "Nice", "to": "Rome"},
            "end": {"by": "flight", "on": "2027-07-18"},
        })],
    )

    [proposal] = world.run()

    first, positioning, *_ = proposal.copy_for_the_group.split("\n\n")
    assert first.startswith("XX100: FCO to JFK")
    assert positioning == (
        "Positioning, for all Travelers together:\n"
        "  NCE to FCO train on Sat 17 Jul 2027, estimate: $570 "
        "(source: https://example.test/trains-1)\n"
        f"  1 extra night near FCO from Sat 17 Jul 2027: $610 (source: {BOOKING})\n"
        f"  JFK to LAX flight on Sun 18 Jul 2027, separate tickets: $1,200 (source: {GOOGLE})"
    )


# --- Reusing connecting-leg award lookups ------------------------------------


def leg_calls(world, origin="JFK", destination="LAX") -> int:
    """Calls the award source got for one connecting leg."""
    return len([s for s in world.award_source.searches if s.covers(origin, destination)])


def both_end_by_flight(on="2027-07-18") -> str:
    end = {"by": "flight", "on": on}
    return picks({"proposal": 1, "end": end}, {"proposal": 2, "end": end})


def two_flights_to_new_york() -> list[AwardSeat]:
    """Two made-up award flights landing at JFK on the same day, so both
    Proposals need the same leg on to LAX."""
    return award() + award(
        flight_numbers="XX200",
        departs_at="2027-07-18T09:00:00",
        arrives_at="2027-07-18T13:00:00",
    )


def leg_on_to_lax() -> FakeAwardSource:
    """A made-up award seat from JFK on to LAX on July 18, after both
    flights to New York land."""
    return FakeAwardSource(award(
        origin="JFK", destination="LAX", flight_numbers="XX9",
        departs_at="2027-07-18T19:00:00", arrives_at="2027-07-18T22:00:00",
        points_per_seat=12_500, taxes_per_seat=usd("6"),
    ))


def test_two_proposals_needing_the_same_leg_on_the_same_day_make_one_call():
    world = World(
        two_flights_to_new_york(), replies=[both_end_by_flight()],
        award_source=leg_on_to_lax(),
    )

    proposals = world.run()

    assert len(proposals) == 2
    assert leg_calls(world) == 1


def test_a_leg_lookup_is_reused_by_later_builds_for_6_hours():
    world = World(award(), replies=[end_by_flight()] * 3, award_source=leg_on_to_lax())
    world.run()

    world.clock.advance(timedelta(hours=5, minutes=59))
    rebuild_with_new_seats(world, award(points_per_seat=54_000))
    assert leg_calls(world) == 1

    world.clock.advance(timedelta(minutes=1))
    rebuild_with_new_seats(world, award(points_per_seat=53_000))
    assert leg_calls(world) == 2


def test_a_failed_leg_lookup_is_not_saved_so_the_next_build_calls_again():
    source = leg_on_to_lax()
    source.failing_routes.add(("JFK", "LAX"))
    world = World(award(), replies=[end_by_flight()] * 2, award_source=source)
    world.run()
    failed = leg_calls(world)

    source.failing_routes.clear()
    [proposal] = world.run()

    assert leg_calls(world) == failed + 1
    assert "award" in proposal.positioning[0].labels


def test_past_the_daily_cap_on_leg_lookups_a_leg_is_priced_in_cash_without_a_call():
    to_newark = award(destination="EWR", flight_numbers="XX300")
    cash = lambda origin: [fare("800", "2027-07-18T19:00:00", "2027-07-18T22:00:00")]
    prices = FakePositioningPrices(fares={
        (origin, "LAX", JULY_18): cash(origin) for origin in ("JFK", "EWR")
    })
    world = World(
        award() + to_newark, prices, replies=[both_end_by_flight()],
        leg_calls_a_day=1,
    )

    proposals = world.run()

    assert leg_calls(world) + leg_calls(world, "EWR", "LAX") == 1
    assert [p.positioning[0].cost for p in proposals] == [usd("800")] * 2


def test_the_leg_lookup_cap_leaves_the_long_haul_searches_their_calls():
    world = World(award(), replies=[end_by_flight()], leg_calls_a_day=1)
    world.run()  # spends the one leg lookup

    world.engine.run_due_searches()

    long_haul = [s for s in world.award_source.searches if not s.covers("JFK", "LAX")]
    assert long_haul


# --- Why a build falls short is logged ----------------------------------------
# A build that falls short is tried again an hour later and can come out
# different, so each lookup that fails says what it looked up and why, and the
# build says in one line what kept it from finishing.


def warnings(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]


def test_a_failed_price_lookup_is_logged_with_what_it_looked_up_and_why(caplog):
    prices = FakePositioningPrices()
    prices.failing = True
    world = World(award(), prices, replies=[end_by_flight()])

    world.run()

    assert any(
        "flight_fares JFK to LAX 2027-07-18" in line and "made-up outage" in line
        and world.brief_id in line
        for line in warnings(caplog)
    )


def test_a_failed_leg_lookup_is_logged_with_its_route_and_day(caplog):
    source = leg_on_to_lax()
    source.failing_routes.add(("JFK", "LAX"))
    world = World(award(), replies=[end_by_flight()], award_source=source)

    world.run()

    assert any(
        "leg lookup JFK to LAX 2027-07-18 failed" in line and world.brief_id in line
        for line in warnings(caplog)
    )


def test_a_build_that_falls_short_says_why_in_one_line(caplog):
    prices = FakePositioningPrices()
    prices.failing = True
    world = World(award(), prices, replies=[end_by_flight()])

    world.run()

    [summary] = [line for line in warnings(caplog) if "incomplete" in line]
    assert world.brief_id in summary
    assert "price lookups failed" in summary  # that day's fares and the next day's


def test_leg_lookups_skipped_for_the_call_budget_are_counted_in_the_summary(caplog):
    to_newark = award(destination="EWR", flight_numbers="XX300")
    world = World(
        award() + to_newark, replies=[both_end_by_flight()], leg_calls_a_day=1,
        award_source=leg_on_to_lax(),
    )
    world.found(award() + to_newark)

    world.run()

    [summary] = [line for line in warnings(caplog) if "incomplete" in line]
    assert "leg lookups skipped for the call budget" in summary


def test_a_failed_model_call_is_named_in_the_summary(caplog):
    world = World(award(), FakePositioningPrices())
    world.model.failing = True

    world.run()

    [summary] = [line for line in warnings(caplog) if "incomplete" in line]
    assert "model call failed" in summary


def test_a_build_that_finishes_logs_no_warning(caplog):
    prices = FakePositioningPrices(fares={("JFK", "LAX", JULY_18): [
        fare("950", "2027-07-18T19:00:00", "2027-07-18T22:00:00")]})
    world = World(award(), prices, replies=[end_by_flight()])

    world.run()

    assert warnings(caplog) == []


# --- No alerts from a build that falls short ------------------------------------
# A build that falls short can keep or drop Proposals the next one won't, so
# its alerts would come and go. Alerts wait for a build that finishes, but not
# past 3 in a row that fall short, so a long outage can't hide new seats.


def alerts(world) -> list[str]:
    return [e.subject for e in world.mailer.sent if "weekly summary" not in e.subject]


def failing_prices() -> FakePositioningPrices:
    prices = FakePositioningPrices()
    prices.failing = True
    return prices


def test_a_build_that_falls_short_sends_no_alert():
    world = World(award(), failing_prices(), replies=[end_by_flight()])
    world.run()

    world.engine.send_alerts()

    assert alerts(world) == []


def test_the_next_build_that_finishes_sends_the_alert():
    prices = failing_prices()
    world = World(award(), prices, replies=[end_by_flight()] * 2)
    world.run()
    world.engine.send_alerts()

    prices.failing = False
    world.run()
    world.engine.send_alerts()

    assert len(alerts(world)) == 1


def test_after_3_builds_in_a_row_fall_short_the_alert_goes_out():
    world = World(award(), failing_prices(), replies=[end_by_flight()] * 3)
    for _ in range(2):
        world.run()
        world.engine.send_alerts()
    assert alerts(world) == []

    world.run()
    world.engine.send_alerts()

    assert len(alerts(world)) == 1


def test_the_thread_says_the_last_build_was_short_until_a_build_finishes():
    world = World(
        award(), FakePositioningPrices(), replies=[end_by_flight()] * 2, in_a_thread=True
    )
    used = world.engine.call_share(world.brief_id).calls_a_day
    for _ in range(used):
        world.engine.run_due_searches()
    world.found(award())

    world.run()  # the award Positioning lookup is skipped for the call budget
    assert world.engine.thread(world.brief_id).last_build_short

    world.clock.advance(timedelta(days=1))
    world.run()
    assert not world.engine.thread(world.brief_id).last_build_short


def test_the_weekly_summary_goes_out_while_alerts_wait():
    world = World(award(), FakePositioningPrices(), replies=[end_by_flight()])
    world.run()
    world.engine.send_alerts()
    world.model.failing = True
    world.found(award(points_per_seat=54_000))
    world.run()

    world.clock.advance(timedelta(days=7))
    world.engine.send_alerts()

    subjects = [e.subject for e in world.mailer.sent]
    assert len(subjects) == 2 and "weekly summary" in subjects[1]
