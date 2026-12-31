"""The spend switch at the Engine seam: once this month's spend for Bedrock,
AWS and Firecrawl together reaches the cap, the Engine skips search picks
and Proposal building, and searches keep running. The spend meter is faked;
every seat and price here is made up."""

import json
from datetime import date, datetime, timezone
from decimal import Decimal

from travel_scout.brief import CardProgram
from travel_scout.engine import REPEAT_INTERVAL, Engine
from travel_scout.fakes import (
    InMemoryFirecrawlCredits,
    FakeAwardSource,
    FakeClock,
    FakeMailer,
    FakeModel,
    FakePositioningPrices,
    FakeSpendMeter,
    InMemoryStorage,
)
from travel_scout.money import Money
from travel_scout.spend import FirecrawlCreditCounter, ModelTokenCounter, MonthlySpend
from travel_scout.ports import AwardSeat, Outcome
from travel_scout.transfer_partners import TransferPartner, TransferPartnerList

from briefs import PE, Y, europe_brief

NOON = datetime(2027, 2, 1, 12, tzinfo=timezone.utc)
PARTNERS = TransferPartnerList(
    partners=(
        TransferPartner(CardProgram.AMEX, "aeroplan"),
        TransferPartner(CardProgram.CAPITAL_ONE, "aeroplan"),
        TransferPartner(CardProgram.CHASE, "united"),
    ),
    last_checked=date(2027, 1, 15),
)


def seats() -> list[AwardSeat]:
    """Made-up Nice to New York award seats that fit the Europe Brief, so a
    build needs Positioning (model and prices) to reach LAX. The award
    source finds them for PICKS_REPLY's search."""
    pe = AwardSeat(
        program="aeroplan",
        origin="NCE",
        destination="JFK",
        departs_on=date(2027, 7, 18),
        cabin=PE,
        points_per_seat=55_000,
        taxes_per_seat=Money(Decimal("100"), "USD"),
        seats_left=9,
        departs_at="2027-07-18T10:00:00",
        arrives_at="2027-07-18T14:00:00",
        flight_numbers="XX100",
    )
    return [pe, AwardSeat(**(vars(pe) | dict(cabin=Y, points_per_seat=30_000)))]


POSITIONING_REPLY = json.dumps(
    {"proposals": [{"proposal": 1, "end": {"by": "flight", "on": "2027-07-18"}}]}
)
PICKS_REPLY = json.dumps(
    {
        "picks": [
            {
                "origins": ["NCE"],
                "destinations": ["JFK"],
                "dates": [["2027-07-18", "2027-07-18"]],
                "programs": [],
            }
        ]
    }
)


class Setup:
    """The Europe Brief running, with the spend meter at `spent`. The model
    answers the day's search picks with PICKS_REPLY, then `replies`."""

    def __init__(self, spent: str = "0", replies=(), meter=None) -> None:
        self.meter = meter or FakeSpendMeter(Decimal(spent))
        self.model = FakeModel([PICKS_REPLY, *replies])
        self.award_source = FakeAwardSource(seats())
        self.prices = FakePositioningPrices()
        self.clock = FakeClock(NOON)
        self.engine = Engine(
            award_source=self.award_source,
            positioning_prices=self.prices,
            model=self.model,
            mailer=FakeMailer(),
            clock=self.clock,
            storage=InMemoryStorage(),
            spend_meter=self.meter,
            planner_email="planner@example.com",
            app_url="https://travel-scout.example",
        )
        self.engine.keep_transfer_partners(PARTNERS)
        self.brief_id = self.engine.draft(europe_brief())
        self.engine.approve(self.brief_id, version=1)

    def seats_found_earlier(self) -> None:
        """Under the cap, picks and a search find NCE to JFK seats. What
        happens after is what the test checks, so the fakes start clean."""
        self.engine.pick_searches()
        self.engine.run_due_searches()
        assert self.engine.search_record(self.brief_id)[-1].outcome == Outcome.SEATS
        self.model.prompts.clear()
        self.award_source.searches.clear()


def at_the_cap_after_seats_were_found(spent="25.00", replies=()) -> Setup:
    setup = Setup(spent="0", replies=replies)
    setup.seats_found_earlier()
    setup.meter.spent_usd = Decimal(spent)
    setup.clock.advance(REPEAT_INTERVAL)  # 18:00: the search is due again
    return setup


def test_at_the_cap_search_picks_are_skipped_without_calling_the_model():
    setup = Setup(spent="25.00")

    setup.engine.pick_searches()

    assert setup.model.prompts == []
    assert setup.engine.todays_searches(setup.brief_id) is None


def test_at_the_cap_proposals_are_not_built_and_nothing_is_priced():
    setup = at_the_cap_after_seats_were_found()

    setup.engine.build_proposals()

    assert setup.engine.proposals(setup.brief_id) == []
    assert setup.model.prompts == []  # no model call to choose Positioning
    assert setup.prices.calls == []  # no Firecrawl call for fares or stays
    assert setup.award_source.searches == []  # no Positioning award checks


def test_at_the_cap_searches_keep_running():
    setup = at_the_cap_after_seats_were_found(spent="31.40")

    setup.engine.run_due_searches()

    assert len(setup.award_source.searches) == 1
    assert setup.engine.search_record(setup.brief_id)[-1].outcome == Outcome.SEATS
    assert setup.engine.call_share(setup.brief_id).used_today == 2


def test_just_under_the_cap_search_picks_and_proposals_run():
    setup = Setup(spent="24.99", replies=[POSITIONING_REPLY])

    setup.seats_found_earlier()  # search picks ran: the model was asked
    setup.engine.build_proposals()

    assert len(setup.engine.todays_searches(setup.brief_id).searches) == 1
    assert setup.engine.proposals(setup.brief_id) != []
    assert len(setup.model.prompts) == 1  # Positioning
    assert setup.prices.calls != []


def test_proposals_are_built_again_once_spend_is_back_under_the_cap():
    """A new month starts the meter again from nothing."""
    setup = at_the_cap_after_seats_were_found(replies=[POSITIONING_REPLY])
    setup.engine.build_proposals()
    assert setup.engine.proposals(setup.brief_id) == []

    setup.meter.spent_usd = Decimal("0.12")
    setup.engine.build_proposals()

    assert setup.engine.proposals(setup.brief_id) != []


def test_at_the_cap_the_planner_is_told_planning_and_proposals_are_paused():
    setup = Setup(spent="25.00")

    warning = setup.engine.spend_warning()

    assert "$25" in warning
    assert "searches keep running" in warning


def test_under_the_cap_there_is_no_spend_warning():
    setup = Setup(spent="19.99")

    assert setup.engine.spend_warning() is None


def test_when_the_spend_cant_be_read_nothing_that_costs_money_runs():
    setup = at_the_cap_after_seats_were_found(spent="0", replies=[POSITIONING_REPLY])
    setup.meter.failing = True

    setup.engine.pick_searches()
    setup.engine.build_proposals()
    setup.engine.run_due_searches()

    assert setup.model.prompts == []
    assert setup.prices.calls == []
    assert len(setup.award_source.searches) == 1  # searches keep running
    assert "couldn't be read" in setup.engine.spend_warning()


# --- Firecrawl credits count toward the cap -----------------------------------


def test_firecrawl_credits_kept_this_month_count_toward_the_cap():
    aws_usd = [Decimal(0)]
    credits = InMemoryFirecrawlCredits()
    meter = MonthlySpend(
        aws_spend=lambda: aws_usd[0],
        credits=credits,
        usd_per_credit=Decimal("0.005"),  # made up
        clock=FakeClock(NOON),
    )
    setup = Setup(meter=meter, replies=[POSITIONING_REPLY])
    setup.seats_found_earlier()

    aws_usd[0] = Decimal("20.00")
    count = FirecrawlCreditCounter(credits, FakeClock(NOON))
    for _ in range(200):
        count.for_use("positioning")(5)  # 1,000 credits: $5
    setup.engine.build_proposals()

    assert meter.spent_this_month_usd() == Decimal("25.000")
    assert setup.model.prompts == []
    assert setup.prices.calls == []


def test_without_the_credits_the_same_aws_spend_is_under_the_cap():
    meter = MonthlySpend(
        aws_spend=lambda: Decimal("20.00"),
        credits=InMemoryFirecrawlCredits(),
        usd_per_credit=Decimal("0.005"),
        clock=FakeClock(NOON),
    )
    setup = Setup(meter=meter)

    setup.engine.pick_searches()

    assert len(setup.model.prompts) == 1


def test_credits_from_last_month_do_not_count():
    credits = InMemoryFirecrawlCredits()
    january = FakeClock(datetime(2027, 1, 31, 23, 59, tzinfo=timezone.utc))
    FirecrawlCreditCounter(credits, january).for_use("positioning")(4_000)
    meter = MonthlySpend(
        aws_spend=lambda: Decimal(0),
        credits=credits,
        usd_per_credit=Decimal("0.005"),
        clock=FakeClock(NOON),  # February
    )

    assert meter.spent_this_month_usd() == Decimal(0)


# --- Credits per use, for each job's summary ----------------------------------


def test_the_counter_keeps_credits_by_use_and_tallies_this_run():
    credits = InMemoryFirecrawlCredits()
    count = FirecrawlCreditCounter(credits, FakeClock(NOON))

    count.start_run()
    count.for_use("positioning")(5)
    count.for_use("cash")(5)
    count.for_use("cash")(3)

    assert count.this_run() == {"positioning": 5, "cash": 8}
    assert credits.used_on(NOON.date(), "cash") == 8
    assert credits.used(NOON.strftime("%Y-%m")) == 13


def test_a_new_run_starts_its_tally_from_zero():
    # A warm Lambda keeps the counter between runs.
    count = FirecrawlCreditCounter(InMemoryFirecrawlCredits(), FakeClock(NOON))
    count.for_use("cash")(5)

    count.start_run()

    assert count.this_run() == {"positioning": 0, "cash": 0}


# --- Model tokens per run, for each job's summary -----------------------------


def test_the_token_counter_adds_up_this_runs_model_calls():
    tokens = ModelTokenCounter()

    tokens.start_run()
    tokens.used(1_000, 200)
    tokens.used(3_000, 4_500)

    assert tokens.this_run() == {"input": 4_000, "output": 4_700, "calls": 2}


def test_a_new_run_starts_its_token_tally_from_zero():
    # A warm Lambda keeps the counter between runs.
    tokens = ModelTokenCounter()
    tokens.used(1_000, 200)

    tokens.start_run()

    assert tokens.this_run() == {"input": 0, "output": 0, "calls": 0}


def test_each_model_call_logs_its_tokens_and_nothing_else(caplog):
    # The Chat isn't a job with a summary, so its calls are added up from
    # these lines.
    tokens = ModelTokenCounter()

    with caplog.at_level("INFO"):
        tokens.used(1_000, 200)

    [record] = caplog.records
    assert record.getMessage() == "Model call: 1000 input tokens, 200 output tokens"
