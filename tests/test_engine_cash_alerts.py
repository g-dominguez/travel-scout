"""Cash alerts at the Engine seam: a running Cash Brief's kept fares in, the
emails through the fake mailer and the thread's news out. No real email is
sent. Fares are made up."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from briefs import cash_brief
from travel_scout.brief import BriefHistory, Cabin, EndReason
from travel_scout.chat import MessageKind, Thread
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
from travel_scout.ports import (
    CashFareResult,
    CashFlight,
    CashResult,
    CashSearch,
    CashSegment,
)

PLANNER = "planner@example.com"
NOW = datetime(2027, 4, 1, 12, tzinfo=UTC)
DAY = timedelta(days=1)


class World:
    def __init__(self) -> None:
        self.clock = FakeClock(NOW)
        self.mailer = FakeMailer()
        self.storage = InMemoryStorage()
        self.engine = Engine(
            award_source=FakeAwardSource(),
            positioning_prices=FakePositioningPrices(),
            model=FakeModel(),
            mailer=self.mailer,
            clock=self.clock,
            storage=self.storage,
            spend_meter=FakeSpendMeter(),
            planner_email=PLANNER,
            app_url="https://travel-scout.example",
        )
        self.brief_id = self.storage.add_thread(Thread(owner_id="planner-1", messages=()))
        self.storage.save_brief(self.brief_id, BriefHistory(cash_brief()))
        self.engine.approve(self.brief_id, 1)

    def seen(self, price: int) -> None:
        """A good economy search for May 4 found one fare, now."""
        self.storage.save_cash_result(
            self.brief_id,
            CashResult(
                search=CashSearch("DEN", "/m/04jpl", date(2027, 5, 4), Cabin.ECONOMY),
                seen_at=self.clock.now(),
                result=CashFareResult(
                    flights=(
                        CashFlight(
                            price=Decimal(price),
                            currency="USD",
                            stops=0,
                            duration_minutes=540,
                            segments=(
                                CashSegment("XX", "100", "DEN", "LHR", "2027-05-04T18:00:00", "2027-05-05T10:00:00", "economy"),
                            ),
                            cabin_matches=True,
                        ),
                    ),
                    price_level="low",
                    lowest_price=None,
                    search_url="https://flights.example/den-lon",
                    credits=5,
                ),
            ),
        )

    def alerts(self) -> list:
        before = len(self.mailer.sent)
        self.engine.send_alerts()
        return self.mailer.sent[before:]

    def proposals_news(self) -> list[str]:
        return [
            m.text
            for m in self.storage.thread(self.brief_id).messages
            if m.kind == MessageKind.PROPOSALS
        ]


def test_a_cash_briefs_first_results_are_emailed_once_and_said_in_the_thread():
    world = World()
    assert world.alerts() == []  # nothing found yet
    world.seen(3_000)
    [email] = world.alerts()
    assert email.to == PLANNER
    assert email.subject.startswith("Travel Scout: first results, DEN to London")
    assert "https://flights.example/den-lon" in email.body
    assert email.body.rstrip().endswith(
        f"https://travel-scout.example/?scout={world.brief_id}"
    )
    assert world.proposals_news() == ["Alert sent: first results."]
    world.clock.advance(DAY)
    assert world.alerts() == []


def test_the_next_check_compares_against_the_fare_emailed():
    world = World()
    world.seen(3_000)
    world.alerts()
    world.clock.advance(DAY)
    world.seen(2_880)  # 4% down: not worth an email
    assert world.alerts() == []
    world.clock.advance(DAY)
    world.seen(2_850)  # 5% under the $3,000 emailed
    [email] = world.alerts()
    assert email.body.startswith("Cheapest economy fare dropped from $3,000 to $2,850.")
    assert world.proposals_news()[-1] == "Alert sent: price dropped."


def test_a_cash_brief_gets_its_weekly_summary():
    world = World()
    world.seen(3_000)
    world.alerts()
    world.clock.advance(7 * DAY)
    [summary] = world.alerts()
    assert summary.subject == "Travel Scout weekly summary: DEN to London, United Kingdom"
    assert summary.body.startswith("1 alert this week.")


def test_an_ended_cash_brief_gets_no_alerts():
    world = World()
    history = world.storage.brief(world.brief_id)
    history.end(EndReason.STOPPED)
    world.storage.save_brief(world.brief_id, history)
    world.seen(3_000)
    assert world.alerts() == []
