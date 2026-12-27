"""Tests at the Engine seam: called the way the scheduled jobs and chat call it,
with in-memory fakes for every port. Award seats here are made up."""

from datetime import date, datetime, timezone
from decimal import Decimal

from travel_scout.brief import Cabin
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
from travel_scout.ports import AwardSeat, Money

from briefs import europe_brief, solo_brief


def make_engine(award_source: FakeAwardSource) -> Engine:
    return Engine(
        award_source=award_source,
        positioning_prices=FakePositioningPrices(),
        model=FakeModel(),
        mailer=FakeMailer(),
        clock=FakeClock(datetime(2027, 2, 1, 12, tzinfo=timezone.utc)),
        storage=InMemoryStorage(),
        spend_meter=FakeSpendMeter(),
    )


def made_up_seat(**changes) -> AwardSeat:
    values = dict(
        program="aeroplan",
        origin="BOS",
        destination="HND",
        departs_on=date(2027, 3, 3),
        cabin=Cabin.BUSINESS,
        points_per_seat=85_000,
        taxes_per_seat=Money(Decimal("56.10"), "USD"),
        seats_left=2,
    )
    return AwardSeat(**(values | changes))


def test_an_approved_brief_is_searched_and_gets_a_proposal():
    engine = make_engine(FakeAwardSource([made_up_seat()]))
    brief_id = engine.draft(solo_brief())

    engine.approve(brief_id, version=1)
    engine.run_due_searches()
    engine.build_proposals()

    [proposal] = engine.proposals(brief_id)
    [choice] = proposal.choices
    assert choice.booking_group == "Gus"
    assert choice.cabin == Cabin.BUSINESS
    assert choice.program == "aeroplan"
    assert choice.points_per_seat == 85_000
    assert choice.taxes_per_seat == Money(Decimal("56.10"), "USD")


def test_a_brief_that_is_not_approved_runs_no_searches():
    award_source = FakeAwardSource([made_up_seat()])
    engine = make_engine(award_source)
    brief_id = engine.draft(solo_brief())

    engine.run_due_searches()
    engine.build_proposals()

    assert award_source.searches == []
    assert engine.proposals(brief_id) == []


def test_a_search_asks_for_every_cabin_some_booking_group_accepts():
    award_source = FakeAwardSource()
    engine = make_engine(award_source)
    brief_id = engine.draft(europe_brief())

    engine.approve(brief_id, version=1)
    engine.run_due_searches()

    [search] = award_source.searches
    assert search.cabins == {Cabin.PREMIUM_ECONOMY, Cabin.ECONOMY}
