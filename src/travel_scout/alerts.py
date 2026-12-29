"""The alert decider: which emails go out, from the current Proposals and the
alert history. Plain code, no model, no sending."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta

from travel_scout.brief import Brief
from travel_scout.money import Money
from travel_scout.ports import Email
from travel_scout.proposal import Proposal, unnumbered_flight

SUMMARY_EVERY = timedelta(days=7)

FlightKey = tuple[str, str, date, str | None, str | None]


def flight_key(proposal: Proposal) -> FlightKey:
    """What makes two Proposals the same flight. Without flight numbers, the
    program and airlines take their place, as the builder keeps such
    flights apart by them."""
    p = proposal
    flight = p.flight_numbers
    if not flight:
        programs, airlines = unnumbered_flight(p)
        flight = f"no flight numbers: {programs}, airlines {airlines or 'not given'}"
    return (p.origin, p.destination, p.departs_on, flight, p.departs_at)


def _old_flight_key(proposal: Proposal) -> FlightKey | None:
    """The key a flight without numbers had before the program and airlines
    were in it, as alert histories stored then hold it."""
    p = proposal
    if p.flight_numbers:
        return None
    return (p.origin, p.destination, p.departs_on, p.flight_numbers, p.departs_at)


@dataclass(frozen=True)
class AlertedFlight:
    """A flight as it stood when it was last alerted."""

    points: int
    cash: Money | None  # taxes and fees for every Traveler; None when unknown
    low_on_seats: bool = False  # as of the last decision, alerted or not
    on_the_list: bool = True  # as of the last decision, alerted or not
    change: str | None = None  # why the last alert email named it, if it did
    # Points per seat by Booking Group when alerted, and before that on a
    # "price dropped". Empty in histories saved before they were kept.
    points_per_seat: Mapping[str, int] = field(default_factory=dict)
    was_points_per_seat: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class AlertHistory:
    """What a Brief has been alerted about so far."""

    flights: Mapping[FlightKey, AlertedFlight] = field(default_factory=dict)
    started: datetime | None = None  # the first decision, UTC
    last_summary: datetime | None = None
    alerts_since_summary: int = 0  # Proposals alerted since the last summary
    questions_emailed: frozenset[int] = frozenset()  # Stretch question numbers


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
) -> AlertDecision:
    flights = {
        key: replace(flight, on_the_list=False)
        for key, flight in history.flights.items()
    }
    alerts: list[tuple[str, Proposal]] = []
    for p in proposals:
        key = flight_key(p)
        last = history.flights.get(key)
        old_key = _old_flight_key(p)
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
        body = "\n\n".join(
            [_alert_text(reason, p) for reason, p in alerts] + [thread_link]
        )
        emails.append(Email(to=to, subject=f"Travel Scout alert: {route}", body=body))
    started = history.started or now
    alerted = history.alerts_since_summary + len(alerts)
    last_summary = history.last_summary
    if now - (last_summary or started) >= SUMMARY_EVERY:
        emails.append(
            Email(
                to=to,
                subject=f"Travel Scout weekly summary: {route}",
                body=_summary_text(proposals, alerted, thread_link),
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
    proposals: Sequence[Proposal], alerted: int, thread_link: str
) -> str:
    if alerted == 0:
        news = "Nothing new this week."
    else:
        news = f"{alerted} Proposal{'s' if alerted != 1 else ''} alerted this week."
    if proposals:
        on_the_list = f"{len(proposals)} on the list now, best first:"
        listed = [_proposal_text(p) for p in proposals]
    else:
        on_the_list = "No Proposals on the list now. The Brief is still running."
        listed = []
    return "\n\n".join([news, on_the_list, *listed, thread_link])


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


def _alert_text(reason: str, proposal: Proposal) -> str:
    return f"{reason}: {_proposal_text(proposal)}"


def _proposal_text(proposal: Proposal) -> str:
    labels = f"({', '.join(proposal.labels)}) " if proposal.labels else ""
    lines = [f"{labels}{proposal.flight_line}", f"  {_price(proposal)}"]
    lines += [f"  {count.text}" for count in proposal.seats]
    return "\n".join(lines)


def _price(proposal: Proposal) -> str:
    """E.g. "390,000 points and $600.00 taxes and fees for everyone"."""
    cash = proposal.cash
    if cash is None:
        taxes = "taxes and fees not known"
    elif cash.currency == "USD":
        taxes = f"${cash.amount:,.2f} taxes and fees"
    else:
        taxes = f"{cash.amount:,.2f} {cash.currency} taxes and fees"
    return f"{proposal.points:,} points and {taxes} for everyone"


def _price_dropped(proposal: Proposal, last: AlertedFlight) -> bool:
    """Cheaper in points or cash, and dearer in neither. Cash is only compared
    when both amounts are known and in the same currency."""
    points = proposal.points - last.points
    cash = 0
    now = proposal.cash
    if now is not None and last.cash is not None and now.currency == last.cash.currency:
        cash = now.amount - last.cash.amount
    return points <= 0 and cash <= 0 and (points < 0 or cash < 0)
