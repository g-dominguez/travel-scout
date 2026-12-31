"""The alert decider: which emails go out, from the current Proposals and the
alert history. Plain code, no model, no sending."""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from travel_scout.alert_email import alert_subject, alert_text, grouped_text
from travel_scout.alert_history import (
    AlertedFlight,
    AlertHistory,
    FlightKey,
    flight_key,
    old_flight_key,
)
from travel_scout.brief import Brief
from travel_scout.picks_view import picks_view
from travel_scout.ports import Email
from travel_scout.proposal import Proposal
from travel_scout.proposal_days import group_by_day

SUMMARY_EVERY = timedelta(days=7)

# Kept importable from here, where they lived first.
__all__ = [
    "AlertDecision",
    "AlertHistory",
    "AlertedFlight",
    "FlightKey",
    "decide_alerts",
    "flight_key",
]


@dataclass(frozen=True)
class AlertDecision:
    emails: tuple[Email, ...]
    history: AlertHistory
    changes: tuple[str, ...] = ()  # why the alert email named each flight, in its order


def decide_alerts(
    brief: Brief,
    proposals: Sequence[Proposal],
    history: AlertHistory,
    *,
    now: datetime,
    to: str,
    thread_link: str,
    hold_flight_alerts: bool = False,
) -> AlertDecision:
    """`hold_flight_alerts` sends no flight alert and leaves what the history
    says about each flight as it was; a weekly summary still goes out."""
    flights = {
        key: replace(flight, on_the_list=False)
        for key, flight in history.flights.items()
    }
    alerts: list[tuple[str, Proposal]] = []
    if hold_flight_alerts:
        flights = dict(history.flights)
        proposals_to_alert: Sequence[Proposal] = ()
    else:
        proposals_to_alert = proposals
    for p in proposals_to_alert:
        key = flight_key(p)
        last = history.flights.get(key)
        old_key = old_flight_key(p)
        if last is None and old_key in history.flights and old_key in flights:
            # Moved to the new key once; another program's flight that
            # shared the old key is then new.
            last = history.flights[old_key]
            del flights[old_key]
        reason = _reason_to_alert(p, last)
        if reason:
            alerts.append((reason, p))
            flights[key] = AlertedFlight(
                p.points,
                p.cash,
                _low_on_seats(p),
                change=reason,
                points_per_seat=_points_per_seat(p),
                was_points_per_seat=(
                    last.points_per_seat if last and reason == "price dropped" else {}
                ),
            )
        elif last is not None:
            flights[key] = replace(
                last, low_on_seats=_low_on_seats(p), on_the_list=True
            )
    if alerts:
        # The labels the tab shows are this email's: a flight it leaves out
        # loses the label an earlier email gave it.
        named = {flight_key(p) for _, p in alerts}
        flights = {
            key: flight if key in named else replace(flight, change=None)
            for key, flight in flights.items()
        }
    route = f"{brief.origin} to {brief.destination}"
    emails = []
    if alerts:
        days = group_by_day(proposals, replace(history, flights=flights), now, brief)
        chosen = picks_view(proposals, brief, now)
        body = "\n\n".join([alert_text(days, chosen, thread_link), thread_link])
        emails.append(
            Email(to=to, subject=alert_subject(len(alerts), route, days), body=body)
        )
    started = history.started or now
    alerted = history.alerts_since_summary + len(alerts)
    last_summary = history.last_summary
    if now - (last_summary or started) >= SUMMARY_EVERY:
        emails.append(
            Email(
                to=to,
                subject=f"Travel Scout weekly summary: {route}",
                body=_summary_text(brief, proposals, alerted, thread_link, now),
            )
        )
        last_summary, alerted = now, 0
    return AlertDecision(
        emails=tuple(emails),
        history=replace(
            history,
            flights=flights,
            started=started,
            last_summary=last_summary,
            alerts_since_summary=alerted,
        ),
        changes=tuple(reason for reason, _ in alerts),
    )


def _summary_text(
    brief: Brief,
    proposals: Sequence[Proposal],
    alerted: int,
    thread_link: str,
    now: datetime,
) -> str:
    if alerted == 0:
        news = "Nothing new this week."
    else:
        news = f"{alerted} Proposal{'s' if alerted != 1 else ''} alerted this week."
    if not proposals:
        listed = "No Proposals on the list now. The Brief is still running."
    else:
        # No change labels: they'd be an older alert's.
        days = group_by_day(proposals, AlertHistory(), now, brief)
        listed = grouped_text(days, picks_view(proposals, brief, now), thread_link)
    return f"{news}\n\n{listed}\n\n{thread_link}"


def _reason_to_alert(proposal: Proposal, last: AlertedFlight | None) -> str | None:
    """Why this Proposal should be alerted now, or None if it shouldn't."""
    if last is None:
        return "New"
    if not last.on_the_list:
        return "back in availability"
    if _price_dropped(proposal, last):
        return "price dropped"
    if _low_on_seats(proposal) and not last.low_on_seats:
        return "seats running low"
    return None


def _points_per_seat(proposal: Proposal) -> dict[str, int]:
    return {c.booking_group: c.points_per_seat for c in proposal.choices}


def _low_on_seats(proposal: Proposal) -> bool:
    """Fewer seats left than the Travelers booking them plus one, in some
    cabin and program the Proposal books."""
    return any(
        count.left is not None and count.left < count.needed + 1
        for count in proposal.seats
    )


def _price_dropped(proposal: Proposal, last: AlertedFlight) -> bool:
    """Cheaper in points or cash, and dearer in neither. Cash is only compared
    when both amounts are known and in the same currency."""
    points = proposal.points - last.points
    cash = 0
    now = proposal.cash
    if now is not None and last.cash is not None and now.currency == last.cash.currency:
        cash = now.amount - last.cash.amount
    return points <= 0 and cash <= 0 and (points < 0 or cash < 0)
