"""This month's spend for the spend cap: AWS (Bedrock included) plus
Firecrawl credits converted to dollars.

AWS reports its own spend (see `aws_spend.BudgetSpend`). Firecrawl doesn't,
so every credit the Firecrawl adapter spends is kept per calendar month (UTC,
like AWS billing) and converted at a configured dollars-per-credit price.
"""

from collections.abc import Callable
from datetime import datetime, timezone
from decimal import Decimal
from typing import Protocol

from travel_scout.ports import Clock

FIRECRAWL_USD_PER_CREDIT_PLACEHOLDER = Decimal("0.01")
"""PLACEHOLDER until Stage 0 finds Firecrawl's real price per credit (PLAN.md).
Set the real price with the `firecrawlUsdPerCredit` stack setting. This guess
is meant to be on the high side, so the cap trips early rather than late."""


class FirecrawlCredits(Protocol):
    """Firecrawl credits spent, kept per month ("YYYY-MM")."""

    def add(self, month: str, credits: int) -> None: ...

    def used(self, month: str) -> int: ...


def month_of(at: datetime) -> str:
    """The calendar month, UTC, as "YYYY-MM"."""
    return at.astimezone(timezone.utc).strftime("%Y-%m")


class FirecrawlCreditCounter:
    """Keeps credits as they're spent, under the month they're spent in. Pass
    it to the Firecrawl adapter as `on_credits`."""

    def __init__(self, credits: FirecrawlCredits, clock: Clock) -> None:
        self._credits = credits
        self._clock = clock

    def __call__(self, credits: int) -> None:
        self._credits.add(month_of(self._clock.now()), credits)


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
