"""This month's spend for the spend cap: AWS (Bedrock included) plus
Firecrawl credits converted to dollars.

AWS reports its own spend (see `aws_spend.BudgetSpend`). Firecrawl doesn't,
so every credit the Firecrawl adapter spends is kept per calendar month (UTC,
like AWS billing) and converted at a configured dollars-per-credit price.
"""

import logging
from collections.abc import Callable
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Protocol

from travel_scout.ports import Clock

logger = logging.getLogger(__name__)

FIRECRAWL_USD_PER_CREDIT_PLACEHOLDER = Decimal("0.01")
"""PLACEHOLDER until Stage 0 finds Firecrawl's real price per credit (PLAN.md).
Set the real price with the `firecrawlUsdPerCredit` stack setting. This guess
is meant to be on the high side, so the cap trips early rather than late."""


POSITIONING = "positioning"
CASH = "cash"
USES = (POSITIONING, CASH)
"""What Firecrawl credits are spent on: pricing Positioning, or searching
cash fares for Cash Briefs (which have a daily allowance)."""


class FirecrawlCredits(Protocol):
    """Firecrawl credits spent: a total per month ("YYYY-MM") and a count per
    UTC day and use."""

    def add(self, day: date, use: str, credits: int) -> None: ...

    def used(self, month: str) -> int: ...

    def used_on(self, day: date, use: str) -> int: ...


def month_of(at: datetime) -> str:
    """The calendar month, UTC, as "YYYY-MM"."""
    return month_of_day(day_of(at))


def day_of(at: datetime) -> date:
    """The calendar day, UTC."""
    return at.astimezone(timezone.utc).date()


def month_of_day(day: date) -> str:
    return day.strftime("%Y-%m")


def day_field(day: date, use: str) -> str:
    """Where a day's count for one use is kept, e.g. "cash#2027-02-14"."""
    return f"{use}#{day.isoformat()}"


class FirecrawlCreditCounter:
    """Keeps credits as they're spent, under the day, month and use they're
    spent in, and tallies what the current run spent by use for its job
    summary. Give each Firecrawl adapter `for_use(...)` as its `on_credits`."""

    def __init__(self, credits: FirecrawlCredits, clock: Clock) -> None:
        self._credits = credits
        self._clock = clock
        self._this_run = dict.fromkeys(USES, 0)

    def for_use(self, use: str) -> Callable[[int], None]:
        def spent(credits: int) -> None:
            self._this_run[use] = self._this_run.get(use, 0) + credits
            self._credits.add(day_of(self._clock.now()), use, credits)

        return spent

    def start_run(self) -> None:
        """Starts the tally again: a warm Lambda keeps the counter between runs."""
        self._this_run = dict.fromkeys(USES, 0)

    def this_run(self) -> dict[str, int]:
        """Credits spent since `start_run`, by use."""
        return dict(self._this_run)


class ModelTokenCounter:
    """Tallies the model's tokens for the current run's job summary, and logs
    one line per call so the Chat's calls can be added up from its logs.
    Give the model `used` as its `on_usage`.

    Tokens only, no dollars: that would mean keeping Bedrock's prices here.
    Bedrock's cost already reaches the spend cap through AWS's own spend."""

    def __init__(self) -> None:
        self.start_run()

    def used(self, input_tokens: int, output_tokens: int) -> None:
        self._input += input_tokens
        self._output += output_tokens
        self._calls += 1
        logger.info(
            "Model call: %d input tokens, %d output tokens", input_tokens, output_tokens
        )

    def start_run(self) -> None:
        """Starts the tally again: a warm Lambda keeps the counter between runs."""
        self._input = self._output = self._calls = 0

    def this_run(self) -> dict[str, int]:
        """Tokens used and model calls made since `start_run`."""
        return {"input": self._input, "output": self._output, "calls": self._calls}


class MonthlySpend:
    """The SpendMeter: AWS's month-to-date spend plus this month's Firecrawl
    credits at `usd_per_credit`."""

    def __init__(
        self,
        *,
        aws_spend: Callable[[], Decimal],
        credits: FirecrawlCredits,
        usd_per_credit: Decimal,
        clock: Clock,
    ) -> None:
        self._aws_spend = aws_spend
        self._credits = credits
        self._usd_per_credit = usd_per_credit
        self._clock = clock

    def spent_this_month_usd(self) -> Decimal:
        credits = self._credits.used(month_of(self._clock.now()))
        return self._aws_spend() + credits * self._usd_per_credit
