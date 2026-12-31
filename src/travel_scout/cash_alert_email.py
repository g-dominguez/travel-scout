"""The cash alert email's text and the Cash Brief's weekly summary listing,
laid out like the award alerts': the news on top, the Cheapest pick, then each
departure date with its best fares per cabin and the Google Flights link.
Plain text, short lines, for reading on a phone. The Scout never books."""

from collections.abc import Sequence
from datetime import date
from decimal import Decimal

from travel_scout.alert_email import RULE
from travel_scout.brief import CashBrief
from travel_scout.cash_proposals import CabinProposals, CashDay, CashProposal, CashProposals
from travel_scout.trip_text import date_span

TOP = 3  # fares shown per cabin; the rest are in the Proposals tab

REASON_WORDS = {
    # the decider's reason -> how the subject says it
    "first results": "first results",
    "price dropped": "price drop",
    "under the Cash Limit": "under the Cash Limit",
}


def route(brief: CashBrief) -> str:
    return f"{brief.origin.label} to {brief.destination.label}"


def cash_alert_subject(
    reasons: Sequence[str], brief: CashBrief, proposals: CashProposals
) -> str:
    """E.g. "Travel Scout: price drop, DEN to London, United Kingdom, May 4-6"."""
    words = [REASON_WORDS.get(r, r) for r in reasons]
    said = " and ".join(words) if len(words) < 3 else f"{', '.join(words[:-1])} and {words[-1]}"
    days = proposals.days
    return f"Travel Scout: {said}, {route(brief)}, {date_span(days[0].day, days[-1].day)}"


def cash_alert_text(
    news: Sequence[str], brief: CashBrief, proposals: CashProposals, thread_link: str
) -> str:
    """The news lines, how to read the prices, then the listing."""
    head = "\n".join([*news, _note(brief)])
    return "\n\n".join([head, cash_listing(brief, proposals), thread_link])


def cash_listing(brief: CashBrief, proposals: CashProposals) -> str:
    """The Cheapest pick, then each day."""
    return "\n\n".join([*_pick(brief, proposals), *(_day(brief, d) for d in proposals.days)])


def _note(brief: CashBrief) -> str:
    n = brief.party.total
    whom = "1 Traveler" if n == 1 else f"all {n} Travelers"
    return f"Prices are for {whom}. Top {TOP} per cabin; the rest are in the app."


def _pick(brief: CashBrief, proposals: CashProposals) -> list[str]:
    """E.g.
    PICKS
    Cheapest
       DEN → London, United Kingdom · Tue, May 4
       $2,000 for 3 · $666.67/person
       09:00  XX100 to LHR · 1 stop · 10h
       <its Google Flights search>
    Nothing when there is no pick."""
    pick = proposals.cheapest
    if pick is None:
        return []
    p = next(
        p
        for d in proposals.days
        for c in d.cabins
        for p in c.proposals
        if p.proposal_id == pick.proposal_id
    )
    title = f"Cheapest ({pick.cabin})" if pick.cabin else "Cheapest"
    rows = [
        f"{brief.origin.label} → {brief.destination.label} · {_weekday(p.on)}",
        _price(p, brief),
        f"{_flight(p)} · {_stops(p)}{_duration(p)}",
        p.search_url,
    ]
    return ["\n".join(["PICKS", title, *(f"   {row}" for row in rows)])]


def _day(brief: CashBrief, day: CashDay) -> str:
    name = _weekday(day.day).upper()
    heading = f"{RULE}\n{name}\n{RULE}"
    return "\n\n".join([heading, *(_cabin(brief, c) for c in day.cabins)])


def _cabin(brief: CashBrief, cabin: CabinProposals) -> str:
    """E.g.
    ▸ ECONOMY · lowest seen $2,000 on Apr 2
    then the top fares and each Google Flights search they came from."""
    header = f"▸ {cabin.cabin.value.upper()}"
    lowest = cabin.proposals[0].lowest_seen if cabin.proposals else None
    if lowest is not None:
        header += f" · lowest seen {_money(lowest.price, lowest.currency)} on {_short(lowest.on)}"
    shown = cabin.proposals[:TOP]
    links = dict.fromkeys(p.search_url for p in shown)
    return "\n\n".join(
        [
            header,
            *(_line(p, brief) for p in shown),
            "\n".join(f"   Google Flights: {url}" for url in links),
        ]
    )


def _line(p: CashProposal, brief: CashBrief) -> str:
    """E.g.
    09:00  XX100 to LHR
       $2,000 for 3 · $666.67/person
       1 stop · 10h · typical price · over Cash Limit"""
    labels = [f"{p.price_level} price"] if p.price_level else []
    if not p.cabin_matches:
        labels.append("another cabin")
    if p.over_cash_limit:
        labels.append("over Cash Limit")
    if p.as_of:
        labels.append(f"as of {_short(p.as_of)}")
    details = " · ".join([f"{_stops(p)}{_duration(p)}", *labels])
    return "\n".join([_flight(p), f"   {_price(p, brief)}", f"   {details}"])


def _flight(p: CashProposal) -> str:
    """E.g. "09:00  XX100 + XX7 to LHR"."""
    time = p.departs_at[11:16] if p.departs_at and len(p.departs_at) >= 16 else "--:--"
    numbers = " + ".join(f"{s.airline}{s.flight_number}" for s in p.segments) or "Flight"
    lands = f" to {p.segments[-1].destination}" if p.segments else ""
    return f"{time}  {numbers}{lands}"


def _price(p: CashProposal, brief: CashBrief) -> str:
    return (
        f"{_money(p.price, p.currency)} for {brief.party.total} · "
        f"{_money(p.per_person, p.currency, cents=True)}/person"
    )


def _stops(p: CashProposal) -> str:
    if p.stops == 0:
        return "nonstop"
    return f"{p.stops} {'stop' if p.stops == 1 else 'stops'}"


def _duration(p: CashProposal) -> str:
    """E.g. " · 10h" or " · 9h 45m"; nothing when not given."""
    if p.duration_minutes is None:
        return ""
    hours, minutes = divmod(p.duration_minutes, 60)
    return f" · {hours}h" + (f" {minutes}m" if minutes else "")


def _weekday(day: date) -> str:
    return f"{day:%a, %b} {day.day}"


def _short(day: date) -> str:
    return f"{day:%b} {day.day}"


def money(amount: Decimal, currency: str) -> str:
    """Whole units: "$2,000", "1,800 EUR"."""
    return _money(amount, currency)


def _money(amount: Decimal, currency: str, *, cents: bool = False) -> str:
    """"$2,000"; with cents, "$666.67" but "$1,100" when whole."""
    whole = amount == amount.to_integral_value()
    text = f"{amount:,.0f}" if whole or not cents else f"{amount:,.2f}"
    return f"${text}" if currency == "USD" else f"{text} {currency}"
