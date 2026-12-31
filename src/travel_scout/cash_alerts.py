"""The cash alert decider (#57, spec #51 decision 10): which emails go out for a
Cash Brief, from its Cash Proposals and its alert history. Cash prices change
every day, so it emails only for moves worth acting on. Plain code, no model,
no sending."""

from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime
from decimal import Decimal

from travel_scout.alert_history import AlertHistory, CashEmailed
from travel_scout.alerts import SUMMARY_EVERY, AlertDecision
from travel_scout.brief import CashBrief
from travel_scout.cash_alert_email import (
    cash_alert_subject,
    cash_alert_text,
    cash_listing,
    money,
    route,
)
from travel_scout.cash_proposals import CashProposal, CashProposals
from travel_scout.ports import Email

FIRST_RESULTS = "first results"
PRICE_DROPPED = "price dropped"
UNDER_LIMIT = "under the Cash Limit"

DROP_SHARE = Decimal("0.05")
DROP_USD = Decimal(20)
"""A drop is worth an email when it is at least both of these."""


def decide_cash_alerts(
    brief: CashBrief,
    proposals: CashProposals,
    history: AlertHistory,
    *,
    now: datetime,
    to: str,
    thread_link: str,
) -> AlertDecision:
    reasons: list[str] = []
    cash = history.cash
    cheapest = _cheapest_first_choice(brief, proposals)
    if cash is None:
        if proposals.days:
            reasons.append(FIRST_RESULTS)
    elif _dropped(cash.cheapest, cheapest):
        reasons.append(PRICE_DROPPED)
    already_under = cash is not None and cash.under_limit
    if not already_under and _under_limit(brief, proposals):
        reasons.append(UNDER_LIMIT)
    if cash is not None and cash.on == now.date():
        reasons = []  # one cash email a UTC day; tomorrow's check looks again
    emails = []
    if reasons:
        news = _news(reasons, brief, cash, cheapest)
        emails.append(
            Email(
                to=to,
                subject=cash_alert_subject(reasons, brief, proposals),
                body=cash_alert_text(news, brief, proposals, thread_link),
            )
        )
        cash = CashEmailed(
            on=now.date(),
            cheapest=cheapest,
            under_limit=already_under or UNDER_LIMIT in reasons,
        )
    elif cash is not None and cash.cheapest is None and cheapest is not None:
        # The first first-choice fare since the last email: later drops are
        # measured from it.
        cash = replace(cash, cheapest=cheapest)
    started = history.started or now
    alerted = history.alerts_since_summary + len(emails)
    last_summary = history.last_summary
    if now - (last_summary or started) >= SUMMARY_EVERY:
        emails.append(
            Email(
                to=to,
                subject=f"Travel Scout weekly summary: {route(brief)}",
                body=_summary_text(brief, proposals, alerted, thread_link),
            )
        )
        last_summary, alerted = now, 0
    return AlertDecision(
        emails=tuple(emails),
        history=replace(
            history,
            cash=cash,
            started=started,
            last_summary=last_summary,
            alerts_since_summary=alerted,
        ),
        changes=tuple(reasons),
    )


def _summary_text(
    brief: CashBrief, proposals: CashProposals, alerted: int, thread_link: str
) -> str:
    """Like the award Briefs' summary: the week's alerts counted, then the
    fares on the list now."""
    if alerted == 0:
        news = "Nothing new this week."
    else:
        news = f"{alerted} alert{'s' if alerted != 1 else ''} this week."
    if not proposals.days:
        listed = "No Proposals on the list now. The Brief is still running."
    else:
        listed = cash_listing(brief, proposals)
    return f"{news}\n\n{listed}\n\n{thread_link}"


def _news(
    reasons: list[str],
    brief: CashBrief,
    last: CashEmailed | None,
    cheapest: Decimal | None,
) -> list[str]:
    """One line per reason, in the order found."""
    first = brief.acceptable_cabins[0].value
    lines = []
    for reason in reasons:
        if reason == FIRST_RESULTS:
            lines.append("First results for this Cash Brief.")
        elif reason == PRICE_DROPPED and last and last.cheapest and cheapest:
            lines.append(
                f"Cheapest {first} fare dropped from {money(last.cheapest, 'USD')} "
                f"to {money(cheapest, 'USD')}."
            )
        elif reason == UNDER_LIMIT:
            limit = money(Decimal(brief.cash_limit_usd or 0), "USD")
            lines.append(f"A fare in {first} is at or under your {limit} Cash Limit.")
    return lines


def _first_choice(brief: CashBrief, proposals: CashProposals) -> Iterator[CashProposal]:
    """Fares in the first-choice cabin, priced in USD."""
    for day in proposals.days:
        for cabin in day.cabins:
            if cabin.cabin == brief.acceptable_cabins[0]:
                yield from (
                    p for p in cabin.proposals if p.cabin_matches and p.currency == "USD"
                )


def _cheapest_first_choice(brief: CashBrief, proposals: CashProposals) -> Decimal | None:
    return min((p.price for p in _first_choice(brief, proposals)), default=None)


def _under_limit(brief: CashBrief, proposals: CashProposals) -> bool:
    """Some first-choice fare is at or under the Cash Limit. Only ever
    emailed once for a Brief."""
    limit = brief.cash_limit_usd
    return limit is not None and any(p.price <= limit for p in _first_choice(brief, proposals))


def _dropped(emailed: Decimal | None, now: Decimal | None) -> bool:
    if emailed is None or now is None:
        return False
    drop = emailed - now
    return drop >= DROP_USD and drop >= emailed * DROP_SHARE
