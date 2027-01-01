"""Alerts and weekly summaries at the Engine seam, sent through the fake mailer.
No real email is sent. Award seats are made up."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from travel_scout.brief import Cabin, CardProgram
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
from travel_scout.ports import AwardSeat
from travel_scout.transfer_partners import TransferPartner, TransferPartnerList

from briefs import solo_brief

PLANNER = "planner@example.com"
APP = "https://travel-scout.example"
NOON = datetime(2027, 2, 1, 12, tzinfo=UTC)


def made_up_seat() -> AwardSeat:
    """Fits the solo Brief: Boston to Tokyo in business on flight XX200."""
    return AwardSeat(
        program="aeroplan",
        origin="BOS",
        destination="HND",
        departs_on=date(2027, 3, 3),
        cabin=Cabin.BUSINESS,
        points_per_seat=85_000,
        taxes_per_seat=Money(Decimal("56.10"), "USD"),
        seats_left=4,
        departs_at="2027-03-03T11:05:00",
        flight_numbers="XX200",
    )


class Setup:
    def __init__(self, seats=(made_up_seat(),)) -> None:
        self.clock = FakeClock(NOON)
        self.mailer = FakeMailer()
        self.award_source = FakeAwardSource(list(seats))
        self.engine = Engine(
            award_source=self.award_source,
            positioning_prices=FakePositioningPrices(),
            model=FakeModel(),
            mailer=self.mailer,
            clock=self.clock,
            storage=InMemoryStorage(),
            spend_meter=FakeSpendMeter(),
            planner_email=PLANNER,
            app_url=APP,
            # Rounds here stand for later runs; when an identical search
            # may repeat is tested in test_search_runner and test_search_picks.
            repeat_interval=timedelta(0),
        )
        self.engine.keep_transfer_partners(
            TransferPartnerList(
                partners=(TransferPartner(CardProgram.CHASE, "aeroplan"),),
                last_checked=NOON.date(),
            )
        )
        self.brief_id = self.engine.draft(solo_brief())
        self.engine.approve(self.brief_id, version=1)

    def a_round(self) -> list:
        """Search, build Proposals and send alerts; return what was sent."""
        before = len(self.mailer.sent)
        self.engine.run_due_searches()
        self.engine.build_proposals()
        self.engine.send_alerts()
        return self.mailer.sent[before:]


def test_a_new_proposal_is_emailed_to_the_planner_with_a_link_to_the_app():
    """Travel Tabby has no address per Brief yet (#84), so the link opens the
    app's home page, where the Planner taps Scout."""
    setup = Setup()

    [email] = setup.a_round()

    assert email.to == PLANNER
    assert email.subject.startswith("Travel Scout: 1 change, BOS to HND, ")
    assert "XX200" in email.body
    assert email.body.rstrip().endswith(f"{APP}/")
    assert "/briefs/" not in email.body


def test_the_engine_does_not_alert_the_same_flight_twice():
    setup = Setup()
    setup.a_round()

    assert setup.a_round() == []


def test_a_flight_that_sells_out_and_comes_back_is_alerted_again():
    setup = Setup()
    setup.a_round()
    setup.award_source.seats_gone()
    sold_out = setup.a_round()

    setup.award_source.seats_back([made_up_seat()])
    [email] = setup.a_round()

    assert sold_out == []
    assert "↺ BACK" in email.body


def test_the_engine_sends_a_weekly_summary_when_nothing_is_new():
    setup = Setup(seats=())
    assert setup.a_round() == []

    setup.clock.advance(timedelta(days=7))
    [summary] = setup.a_round()

    assert summary.subject == "Travel Scout weekly summary: BOS to HND"
    assert "Nothing new this week." in summary.body


def test_a_brief_that_has_ended_gets_no_alerts_or_summaries():
    setup = Setup()
    setup.engine.stop(setup.brief_id)

    setup.clock.advance(timedelta(days=7))

    assert setup.a_round() == []


def test_send_alerts_says_how_many_emails_each_running_brief_got():
    setup = Setup()
    setup.engine.run_due_searches()
    setup.engine.build_proposals()

    assert setup.engine.send_alerts() == {setup.brief_id: 1}
    assert setup.engine.send_alerts() == {setup.brief_id: 0}


def test_a_test_email_goes_to_the_planner_with_the_apps_link():
    setup = Setup()

    setup.engine.send_test_email()

    [email] = setup.mailer.sent
    assert email.to == PLANNER
    assert email.subject == "Travel Scout test email"
    assert APP in email.body
