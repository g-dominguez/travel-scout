"""A Brief's current award seats, tested at the Engine seam: what each of its
searches last found, together. Every seat here is made up."""

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from travel_scout.brief import Cabin, CardProgram, Reach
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
from travel_scout.ports import AwardSearch, AwardSeat, SearchPicks
from travel_scout.transfer_partners import TransferPartner, TransferPartnerList

from briefs import solo_brief

TODAY = date(2027, 2, 1)
J = Cabin.BUSINESS

FROM_BOSTON = AwardSearch("BOS", "HND", date(2027, 3, 2), date(2027, 3, 4), frozenset({J}))
FROM_NEW_YORK = AwardSearch("JFK", "HND", date(2027, 3, 2), date(2027, 3, 4), frozenset({J}))


def seat(origin: str, flight: str, **changes) -> AwardSeat:
    values = dict(
        program="aeroplan",
        origin=origin,
        destination="HND",
        departs_on=date(2027, 3, 3),
        cabin=J,
        points_per_seat=85_000,
        taxes_per_seat=Money(Decimal("56.10"), "USD"),
        seats_left=4,
        departs_at="2027-03-03T11:00:00",
        arrives_at="2027-03-04T15:00:00",
        flight_numbers=flight,
    )
    return AwardSeat(**(values | changes))


BOSTON_SEAT = seat("BOS", "XX1")
NEW_YORK_SEAT = seat("JFK", "XX2", points_per_seat=80_000)


class World:
    """A solo Brief that may also leave from New York, searched from Boston
    and New York in turn. The model's Positioning picks are unreadable, so
    each end falls back to flying on the award day."""

    def __init__(self, seats: list[AwardSeat]) -> None:
        self.award_source = FakeAwardSource(seats)
        self.prices = FakePositioningPrices()
        self.model = FakeModel(["{}"] * 20)
        self.clock = FakeClock(datetime(2027, 2, 1, 12, tzinfo=timezone.utc))
        self.storage = InMemoryStorage()
        self.engine = Engine(
            award_source=self.award_source,
            positioning_prices=self.prices,
            model=self.model,
            mailer=FakeMailer(),
            clock=self.clock,
            storage=self.storage,
            spend_meter=FakeSpendMeter(),
            planner_email="planner@example.com",
            app_url="https://travel-scout.example",
            # Rounds here stand for later runs; when an identical search
            # may repeat is tested in test_search_runner and test_search_picks.
            repeat_interval=timedelta(0),
        )
        self.engine.keep_transfer_partners(
            TransferPartnerList((TransferPartner(CardProgram.CHASE, "aeroplan"),), TODAY)
        )
        brief = replace(
            solo_brief(), origin_reach=Reach("New York", frozenset({"JFK"}))
        )
        self.brief_id = self.engine.draft(brief)
        self.engine.approve(self.brief_id, version=1)
        self.pick(FROM_BOSTON, FROM_NEW_YORK)

    def pick(self, *searches: AwardSearch) -> None:
        """Today's searches, as the Plan step would have picked them."""
        today = self.clock.now().date()
        self.storage.save_search_picks(
            self.brief_id,
            SearchPicks(
                today,
                searches,
                brief=self.engine.running_brief(self.brief_id),
                programs=frozenset({"aeroplan"}),
            ),
        )

    def search(self, times: int = 1) -> None:
        for _ in range(times):
            self.engine.run_due_searches()

    def flights(self) -> set[str]:
        self.engine.build_proposals()
        return {p.flight_numbers for p in self.engine.proposals(self.brief_id)}


def test_seats_found_by_searches_on_different_routes_all_make_proposals():
    world = World([BOSTON_SEAT, NEW_YORK_SEAT])

    world.search(times=2)

    assert world.flights() == {"XX1", "XX2"}


def test_no_seats_on_one_search_clears_only_that_searchs_seats():
    world = World([BOSTON_SEAT, NEW_YORK_SEAT])
    world.search(times=2)
    world.flights()

    world.award_source.seats_back([BOSTON_SEAT])  # New York sells out
    world.search(times=2)

    assert world.flights() == {"XX1"}


def test_a_failed_call_keeps_that_searchs_last_seats():
    world = World([BOSTON_SEAT, NEW_YORK_SEAT])
    world.search(times=2)
    world.flights()

    world.award_source.failing_routes.add(("JFK", "HND"))
    world.search(times=2)

    assert world.flights() == {"XX1", "XX2"}


def test_a_repeat_search_finding_the_same_seats_rebuilds_nothing():
    world = World([BOSTON_SEAT, NEW_YORK_SEAT])
    world.search(times=2)
    world.flights()
    prompts, price_calls = len(world.model.prompts), len(world.prices.calls)
    award_calls = len(world.award_source.searches)

    for _ in range(3):
        world.search()
        world.flights()

    assert world.flights() == {"XX1", "XX2"}
    assert len(world.model.prompts) == prompts
    assert len(world.prices.calls) == price_calls
    # Only the three runner searches; no Positioning award search.
    assert len(world.award_source.searches) == award_calls + 3


def test_seats_on_flights_that_have_left_are_dropped():
    earlier = seat("BOS", "XX0", departs_on=date(2027, 3, 2), points_per_seat=60_000,
                   departs_at="2027-03-02T11:00:00", arrives_at="2027-03-03T15:00:00")
    world = World([earlier, BOSTON_SEAT])
    world.pick(FROM_BOSTON)
    world.search()
    assert "XX0" in world.flights()

    world.clock.advance(timedelta(days=30))  # March 3: XX0 left yesterday

    assert world.flights() == {"XX1"}


def test_seats_outside_the_briefs_current_dates_are_dropped():
    world = World([BOSTON_SEAT])
    world.pick(FROM_BOSTON)
    world.search()
    assert world.flights() == {"XX1"}

    history = world.storage.brief(world.brief_id)
    later = replace(
        history.runnable(),
        leave_no_earlier_than=date(2027, 3, 10),
        arrive_by=date(2027, 3, 12),
    )
    history.approve(history.revise(later))
    world.storage.save_brief(world.brief_id, history)

    assert world.flights() == set()
