"""Tests at the cash alert decider's seam: a Cash Brief, its Cash Proposals and
its alert history in; the emails to send and the history to keep out. Flights
and prices are made up."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from briefs import cash_brief
from travel_scout.alerts import AlertHistory
from travel_scout.cash_alerts import decide_cash_alerts
from travel_scout.brief import Cabin
from travel_scout.cash_proposals import cash_proposals
from travel_scout.ports import (
    CashFareResult,
    CashFlight,
    CashResult,
    CashSearch,
    CashSegment,
)

Y, PE = Cabin.ECONOMY, Cabin.PREMIUM_ECONOMY
CITY = "/m/04jpl"
DAY_1 = date(2027, 5, 4)
NOW = datetime(2027, 4, 1, 12, tzinfo=UTC)
PLANNER = "planner@example.com"
LINK = "https://travel-scout.example/threads/brief-1"

BRIEF = cash_brief()  # DEN to London, 3 Travelers, economy then PE, $2,400 limit


def fare(price: int, number: str = "100", *, currency: str = "USD") -> CashFlight:
    return CashFlight(
        price=Decimal(price),
        currency=currency,
        stops=1,
        duration_minutes=600,
        segments=(
            CashSegment("XX", number, "DEN", "LHR", "2027-05-04T09:00:00", "2027-05-05T07:00:00", "economy"),
        ),
        cabin_matches=True,
    )


def found(*fares: CashFlight, cabin: Cabin = Y, seen: datetime = NOW) -> CashResult:
    return CashResult(
        search=CashSearch("DEN", CITY, DAY_1, cabin),
        seen_at=seen,
        result=CashFareResult(
            flights=fares,
            price_level="typical",
            lowest_price=None,
            search_url=f"https://flights.example/{DAY_1}/{cabin.name}",
            credits=5,
        ),
    )


def decide(history: AlertHistory, *results: CashResult, now: datetime = NOW, brief=BRIEF):
    proposals = cash_proposals(brief, results, [], now.date())
    return decide_cash_alerts(brief, proposals, history, now=now, to=PLANNER, thread_link=LINK)


def test_first_results_are_emailed_once():
    first = decide(AlertHistory(), found(fare(3_000)))
    assert len(first.emails) == 1
    assert first.changes == ("first results",)
    again = decide(first.history, found(fare(3_000)), now=NOW + timedelta(days=1))
    assert again.emails == ()


NO_LIMIT = replace(BRIEF, cash_limit_usd=None)
DAY = timedelta(days=1)


def after_first(price: int, brief=NO_LIMIT) -> AlertHistory:
    """The history once the first results, cheapest at `price`, were emailed."""
    return decide(AlertHistory(), found(fare(price)), brief=brief).history


def test_a_4_percent_drop_is_not_emailed():
    history = after_first(3_000)
    assert decide(history, found(fare(2_880)), now=NOW + DAY, brief=NO_LIMIT).emails == ()


def test_a_15_dollar_drop_is_not_emailed():
    history = after_first(200)
    assert decide(history, found(fare(185)), now=NOW + DAY, brief=NO_LIMIT).emails == ()


def test_a_drop_of_5_percent_and_20_dollars_is_emailed():
    history = after_first(400)
    dropped = decide(history, found(fare(380)), now=NOW + DAY, brief=NO_LIMIT)
    assert len(dropped.emails) == 1
    assert dropped.changes == ("price dropped",)


def test_drops_are_measured_from_the_price_last_emailed():
    history = after_first(3_000)
    small = decide(history, found(fare(2_880)), now=NOW + DAY, brief=NO_LIMIT)
    assert small.emails == ()
    # 5% below the $3,000 emailed, though only about 1% below yesterday's.
    later = decide(small.history, found(fare(2_850)), now=NOW + 2 * DAY, brief=NO_LIMIT)
    assert later.changes == ("price dropped",)
    # The next drop is measured from $2,850.
    after = decide(later.history, found(fare(2_750)), now=NOW + 3 * DAY, brief=NO_LIMIT)
    assert after.emails == ()


def test_a_cheaper_fare_in_another_currency_is_not_a_price_drop():
    history = after_first(3_000)
    euros = found(fare(3_000), fare(1_000, "200", currency="EUR"))
    assert decide(history, euros, now=NOW + DAY, brief=NO_LIMIT).emails == ()


def test_without_a_first_choice_fare_emailed_drops_count_from_the_first_one_seen():
    history = decide(AlertHistory(), found(fare(3_000), cabin=PE), brief=NO_LIMIT).history
    seen = decide(history, found(fare(1_000)), now=NOW + DAY, brief=NO_LIMIT)
    assert seen.emails == ()
    dropped = decide(seen.history, found(fare(900)), now=NOW + 2 * DAY, brief=NO_LIMIT)
    assert dropped.changes == ("price dropped",)


def test_a_fare_first_at_or_under_the_cash_limit_is_emailed_once():
    history = after_first(2_410, brief=BRIEF)  # the limit is $2,400
    under = decide(history, found(fare(2_400)), now=NOW + DAY)
    assert under.changes == ("under the Cash Limit",)
    still = decide(under.history, found(fare(2_390)), now=NOW + 2 * DAY)
    assert still.emails == ()
    back = decide(still.history, found(fare(2_500)), now=NOW + 3 * DAY)
    again = decide(back.history, found(fare(2_390)), now=NOW + 4 * DAY)
    assert again.emails == ()  # once ever, as the Planner chose


def test_first_results_already_under_the_limit_say_so():
    first = decide(AlertHistory(), found(fare(2_000)))
    assert first.changes == ("first results", "under the Cash Limit")
    assert len(first.emails) == 1


def test_at_most_one_cash_email_a_utc_day():
    history = after_first(3_000)  # emailed at noon
    later = decide(history, found(fare(2_000)), now=NOW + timedelta(hours=11), brief=NO_LIMIT)
    assert later.emails == ()
    next_day = decide(later.history, found(fare(2_000)), now=NOW + timedelta(hours=12), brief=NO_LIMIT)
    assert next_day.changes == ("price dropped",)


def test_two_reasons_on_one_day_go_in_one_email():
    history = after_first(3_000, brief=BRIEF)
    both = decide(history, found(fare(2_000)), now=NOW + DAY)
    assert both.changes == ("price dropped", "under the Cash Limit")
    assert len(both.emails) == 1


def test_the_email_gives_the_reasons_the_cheapest_pick_and_each_day_with_its_google_flights_link():
    history = after_first(3_000, brief=BRIEF)
    economy = found(fare(2_000, "100"), fare(2_600, "200"), seen=NOW + DAY)
    premium = found(fare(3_300, "300"), cabin=PE, seen=NOW + DAY)
    [email] = decide(history, economy, premium, now=NOW + DAY).emails
    assert email.to == PLANNER
    assert email.subject == (
        "Travel Scout: price drop and under the Cash Limit, "
        "DEN to London, United Kingdom, May 4"
    )
    assert email.body == """\
Cheapest economy fare dropped from $3,000 to $2,000.
A fare in economy is at or under your $2,400 Cash Limit.
Prices are for all 3 Travelers. Top 3 per cabin; the rest are in the app.

PICKS
Cheapest
   DEN → London, United Kingdom · Tue, May 4
   $2,000 for 3 · $666.67/person
   09:00  XX100 to LHR · 1 stop · 10h
   https://flights.example/2027-05-04/ECONOMY

━━━━━━━━━━━━━━━━━━━━
TUE, MAY 4
━━━━━━━━━━━━━━━━━━━━

▸ ECONOMY · lowest seen $2,000 on Apr 2

09:00  XX100 to LHR
   $2,000 for 3 · $666.67/person
   1 stop · 10h · typical price

09:00  XX200 to LHR
   $2,600 for 3 · $866.67/person
   1 stop · 10h · typical price · over Cash Limit

   Google Flights: https://flights.example/2027-05-04/ECONOMY

▸ PREMIUM ECONOMY · lowest seen $3,300 on Apr 2

09:00  XX300 to LHR
   $3,300 for 3 · $1,100/person
   1 stop · 10h · typical price · over Cash Limit

   Google Flights: https://flights.example/2027-05-04/PREMIUM_ECONOMY

https://travel-scout.example/threads/brief-1"""


def test_the_first_results_email_says_so():
    [email] = decide(AlertHistory(), found(fare(3_000))).emails
    assert email.subject == "Travel Scout: first results, DEN to London, United Kingdom, May 4"
    assert email.body.startswith("First results for this Cash Brief.\nPrices are for all 3")


def test_the_weekly_summary_counts_the_cash_alerts_and_lists_the_fares():
    history = after_first(3_000, brief=BRIEF)
    quiet = decide(history, found(fare(3_000)), now=NOW + 6 * DAY).history
    [summary] = decide(quiet, found(fare(2_950)), now=NOW + 7 * DAY).emails
    assert summary.subject == "Travel Scout weekly summary: DEN to London, United Kingdom"
    assert summary.body.startswith("1 alert this week.\n\nPICKS\nCheapest\n")
    assert "   $2,950 for 3 · $983.33/person" in summary.body
    assert summary.body.endswith(LINK)
    after = decide(AlertHistory(), found(fare(3_000)), now=NOW + 14 * DAY)
    assert [e.subject for e in after.emails] == [
        "Travel Scout: first results, DEN to London, United Kingdom, May 4"
    ]


def test_a_summary_week_without_cash_alerts_says_nothing_new():
    started = decide(AlertHistory(), brief=BRIEF)
    [summary] = decide(started.history, now=NOW + 7 * DAY).emails
    assert summary.body == (
        "Nothing new this week.\n\n"
        "No Proposals on the list now. The Brief is still running.\n\n" + LINK
    )
