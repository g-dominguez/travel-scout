"""Writing a Cash Brief in the chat. The split of work is the same as for an
award Brief (see `travel_scout.chat`): the model only reads the Planner's
words into values; code decides what is missing, refuses any value the
Planner didn't give, builds the Cash Brief and its card.

A city name becomes a Google city code through the place lookup. Code takes
Google's first city for the name and says so in the thread, and the card
shows it with the airports Google lists for it, so the Planner sees exactly
what will be searched before approving.
"""

import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date

from travel_scout.brief import Cabin, CashBrief, CashPlace, Party
from travel_scout.cash_allowance import (
    DAILY_CASH_CREDITS,
    credits_a_day,
    searches_a_day,
)
from travel_scout.chat_values import Ask, CardRow, airport, normal, stated, whole
from travel_scout.ports import PlaceLookupError, PlaceSuggestion

logger = logging.getLogger(__name__)

PLACE_FIELDS = ("origin", "destination")

# --- The draft -------------------------------------------------------------


@dataclass(frozen=True)
class CashDraft:
    """Every value the Planner has given so far for a Cash Brief. None means
    not given yet."""

    origin: CashPlace | None = None
    destination: CashPlace | None = None
    leave_no_earlier_than: date | None = None
    arrive_by: date | None = None
    arrive_by_stretch_days: int = 0
    party: Party | None = None
    acceptable_cabins: tuple[Cabin, ...] | None = None  # in order of preference
    cash_limit_usd: int | None = None
    max_stops: int | None = None
    airlines: tuple[str, ...] = ()
    avoid_connections: tuple[str, ...] = ()
    preferences: tuple[str, ...] = ()
    every_other_day: bool = False
    # A place name the lookup couldn't turn into a city ("London"), by field.
    # Each is asked about instead of dropped.
    place_words: Mapping[str, str] = field(default_factory=dict)


def missing(draft: CashDraft) -> list[Ask]:
    """Every required value not given yet, in the order the thread asks. The
    Cash Limit is optional, so it isn't one."""
    found = []
    for name in ("origin", "leave_no_earlier_than", "destination", "arrive_by"):
        if name in draft.place_words:
            found.append(Ask(name, draft.place_words[name]))
        elif getattr(draft, name) is None:
            found.append(Ask(name))
    if draft.party is None:
        found.append(Ask("travelers"))
    if not draft.acceptable_cabins:
        found.append(Ask("acceptable_cabins"))
    return found


def asks(draft: CashDraft, vague: list[dict] = ()) -> list[Ask]:
    """What the thread asks: every required value not given yet, then the
    Cash Limit if the Planner hinted at one in vague words ("cheap") without
    giving it. That is asked once; a reply that gives none leaves it out."""
    found = missing(draft)
    hinted = any(entry.get("field") == "cash_limit" for entry in vague)
    if hinted and draft.cash_limit_usd is None:
        found.append(Ask("cash_limit"))
    return found


def brief_from(draft: CashDraft, owner_id: str) -> CashBrief:
    """The Cash Brief a complete draft describes. Only call when nothing is
    missing."""
    return CashBrief(
        owner_id=owner_id,
        origin=draft.origin,
        destination=draft.destination,
        leave_no_earlier_than=draft.leave_no_earlier_than,
        arrive_by=draft.arrive_by,
        party=draft.party,
        acceptable_cabins=draft.acceptable_cabins or (),
        cash_limit_usd=draft.cash_limit_usd,
        arrive_by_stretch_days=draft.arrive_by_stretch_days,
        max_stops=draft.max_stops,
        airlines=draft.airlines,
        avoid_connections=draft.avoid_connections,
        preferences=draft.preferences,
        every_other_day=draft.every_other_day,
    )


def title(draft: CashDraft) -> str | None:
    """The thread's title once both ends are known."""
    if not (draft.origin and draft.destination):
        return None
    text = f"{draft.origin.label} to {draft.destination.label}"
    if draft.arrive_by:
        text += f" by {draft.arrive_by}"
    return text + " (cash)"


# --- The Brief card ---------------------------------------------------------


def card_rows(brief: CashBrief, today: date) -> tuple[CardRow, ...]:
    """Every value of the Cash Brief, exactly, one row each, and what its
    searches cost of the daily allowance."""
    arrive = f"{_place(brief.destination)}, arriving by {brief.arrive_by}"
    if brief.arrive_by_stretch_days:
        arrive += f" (Stretch {brief.arrive_by_stretch_days} days)"
    if brief.max_stops is None:
        stops = "any"
    elif brief.max_stops == 0:
        stops = "nonstop only"
    else:
        stops = str(brief.max_stops)
    every = "every other day" if brief.every_other_day else "once a day"
    cash = (
        f"${brief.cash_limit_usd:,} for all Travelers; fares over it are flagged, not dropped"
        if brief.cash_limit_usd is not None
        else "none"
    )
    return (
        CardRow("Kind", "Cash fares on Google Flights, one way"),
        CardRow("Travelers", party_text(brief.party)),
        CardRow(
            "Acceptable Cabins", ", then ".join(c.value for c in brief.acceptable_cabins)
        ),
        CardRow(
            "From", f"{_place(brief.origin)}, leaving no earlier than {brief.leave_no_earlier_than}"
        ),
        CardRow("To", arrive),
        CardRow("Cash Limit", cash),
        CardRow("Max stops", stops),
        CardRow("Airlines", ", ".join(brief.airlines) or "any"),
        CardRow("Connecting airports to avoid", ", ".join(brief.avoid_connections) or "none"),
        CardRow(
            "Searches",
            f"each departure date {every}: {searches_a_day(brief, today)} searches, "
            f"{credits_a_day(brief, today)} of the {DAILY_CASH_CREDITS} credits a day "
            "Cash Briefs share",
        ),
        CardRow("Preferences", "; ".join(brief.preferences) or "none"),
    )


def _place(place: CashPlace) -> str:
    if place.city_code is None:
        return place.label
    airports = f": {', '.join(place.city_airports)}" if place.city_airports else ""
    return f"{place.label} (Google city code {place.city_code}{airports})"


def party_text(party: Party) -> str:
    parts = [
        (party.adults, "adult", "adults"),
        (party.children, "child", "children"),
        (party.infants_in_seat, "infant in a seat", "infants in a seat"),
        (party.infants_on_lap, "infant on a lap", "infants on a lap"),
    ]
    return ", ".join(f"{n} {one if n == 1 else many}" for n, one, many in parts if n)


# --- What the model is asked -------------------------------------------------

FIELDS_HELP = """\
Fields you may fill, one entry each in "values". Every entry needs "quote":
the Planner's exact words that give the value.
- {"field": "origin" | "destination", "airports": ["IATA", ...]}
  An airport or a short list of airports the Planner named ("from DEN", "LHR
  or LGW").
- {"field": "origin" | "destination", "city": "name"}
  A city the Planner named without airports ("to London"): its name as they
  wrote it. Travel Scout looks up its Google city code.
- {"field": "leave_no_earlier_than" | "arrive_by", "value": "YYYY-MM-DD"}
- {"field": "arrive_by_stretch_days", "value": days}
  Only days past arrive_by the Planner says they'd still accept landing.
  Days between leave_no_earlier_than and arrive_by are the window itself.
- {"field": "travelers", "adults": n, "children": n, "infants_in_seat": n,
   "infants_on_lap": n}  How many of each fly. Leave out a kind not named.
- {"field": "acceptable_cabins",
   "value": ["economy" | "premium economy" | "business" | "first", ...]}
  Cabins everyone will fly in, most preferred first.
- {"field": "cash_limit", "value": US dollars for all Travelers | null}
  Optional. null only when the Planner says there's no limit ("no limit").
- {"field": "max_stops", "value": n}  "nonstop" is 0.
- {"field": "airlines", "value": ["IATA airline code" | "ONEWORLD" |
   "SKYTEAM" | "STAR_ALLIANCE", ...]}  Only these airlines or alliances.
- {"field": "avoid_connections", "value": ["IATA", ...]}  Airports not to
  connect through.
- {"field": "every_other_day", "value": true | false}  Search each date
  every other day instead of daily.
- {"field": "preferences", "value": ["...", ...]}  Order-only preferences,
  such as "morning departures". Give the whole list; it replaces the
  current one."""

QUESTIONS = {
    "origin": "Where do the flights start (an airport, a few airports, or a city)?",
    "destination": "Where do the flights go (an airport, a few airports, or a city)?",
    "leave_no_earlier_than": "What's the earliest date you can leave?",
    "arrive_by": "What date do you need to arrive by?",
    "travelers": "How many are flying: adults, children, infants in a seat, "
    "infants on a lap?",
    "acceptable_cabins": "Which cabins will you fly in, in order of preference?",
    "cash_limit": "What's the most you'd pay in cash for everyone together? "
    'Fares over it are flagged, not dropped. Say "no limit" if there isn\'t one.',
}
PLACE_QUESTIONS = {
    "origin": 'Which airports do you mean by "{about}" for the start?',
    "destination": 'Which airports do you mean by "{about}" for the destination?',
}


def question_text(ask: Ask) -> str:
    """The code's own wording for one ask."""
    if ask.field in PLACE_FIELDS and ask.about:
        return PLACE_QUESTIONS[ask.field].format(about=ask.about)
    text = QUESTIONS[ask.field]
    if ask.vague_words:
        text = f'You said "{ask.vague_words}". ' + text
    return text


# --- Reading the model's values ---------------------------------------------

_NUMERIC = frozenset(
    {
        "leave_no_earlier_than",
        "arrive_by",
        "arrive_by_stretch_days",
        "cash_limit",
        "max_stops",
        "travelers",
    }
)
_WORDS_FOR_A_NUMBER = {
    # Words that give a number without a digit or number word.
    "travelers": re.compile(r"\b(me|myself|solo|alone)\b"),
    "max_stops": re.compile(r"\b(nonstop|non-stop|direct)\b"),
}
_ALLIANCES = {
    "ONEWORLD": "ONEWORLD",
    "ONE WORLD": "ONEWORLD",
    "SKYTEAM": "SKYTEAM",
    "SKY TEAM": "SKYTEAM",
    "STAR ALLIANCE": "STAR_ALLIANCE",
    "STAR_ALLIANCE": "STAR_ALLIANCE",
}


_NO_LIMIT = re.compile(
    r"\b(no (cash |price )?(limit|cap|max|maximum|budget)|unlimited|any price)\b"
)


def _stated(entry: dict, message: str) -> bool:
    """Whether the message holds the entry's quote and, for a number or
    date, a number in it (or words such as "nonstop" that give one). A Cash
    Limit taken away needs words such as "no limit" in its quote."""
    if not stated(entry, message, numeric=frozenset()):
        return False
    if entry.get("field") == "cash_limit" and entry.get("value") is None:
        return bool(_NO_LIMIT.search(normal(str(entry["quote"]))))
    if stated(entry, message, numeric=_NUMERIC):
        return True
    words = _WORDS_FOR_A_NUMBER.get(entry.get("field"))
    return bool(words and words.search(normal(str(entry["quote"]))))


def apply_extraction(
    draft: CashDraft,
    values: list[dict],
    message: str,
    vague: list[dict] = (),
    *,
    find_places: Callable[[str], list[PlaceSuggestion]],
    notes: list[str],
) -> CashDraft:
    """The draft with every value the Planner stated. Anything not stated in
    the message, or not a valid value, is left out. A city is looked up with
    `find_places`; what was read, or why it couldn't be, goes in `notes`,
    and a city that couldn't be read is asked about."""
    for entry in values:
        if not _stated(entry, message):
            continue
        name = entry.get("field")
        if name in PLACE_FIELDS and "city" in entry:
            draft = _apply_city(draft, name, entry, message, find_places, notes)
            continue
        try:
            draft = _apply(draft, entry)
        except (KeyError, TypeError, ValueError, AttributeError):
            continue  # not a value code can use; the ask stays open
    for entry in vague:
        name, words = entry.get("field"), str(entry.get("words") or "").strip()
        if name in PLACE_FIELDS and words and normal(words) in normal(message):
            if getattr(draft, name) is None and name not in draft.place_words:
                draft = _with_place_words(draft, name, words)
    return draft


def _with_place_words(draft: CashDraft, name: str, words: str | None) -> CashDraft:
    pending = {k: v for k, v in draft.place_words.items() if k != name}
    if words:
        pending[name] = words
    return replace(draft, place_words=pending)


def _apply_city(draft, name, entry, message, find_places, notes) -> CashDraft:
    words = str(entry.get("city") or "").strip()
    if not words or normal(words) not in normal(message):
        logger.warning("%s refused: city not in the message", name)
        return draft
    try:
        suggestions = find_places(words)
    except PlaceLookupError as e:
        logger.warning("Looking up a city for %s: %s", name, e)
        notes.append(
            f'I couldn\'t look up "{words}" on Google Flights just now. Name its '
            "airports, or say it again later."
        )
        return _with_place_words(replace(draft, **{name: None}), name, words)
    place = city_from(suggestions)
    if place is None:
        notes.append(f'I couldn\'t find "{words}" on Google Flights.')
        return _with_place_words(replace(draft, **{name: None}), name, words)
    end = "From" if name == "origin" else "To"
    covers = (
        f", which covers {_and(place.city_airports)}" if place.city_airports else ""
    )
    notes.append(
        f'{end}: I read "{words}" as {place.name} (Google city code '
        f"{place.city_code}){covers}. Say if you meant another place or only "
        "some airports."
    )
    return _with_place_words(replace(draft, **{name: place}), name, None)


def city_from(suggestions: list[PlaceSuggestion]) -> CashPlace | None:
    """Google's first city for the name, with the airports Google lists
    right after it in the same city. None if Google suggested no city."""
    for index, suggestion in enumerate(suggestions):
        if suggestion.kind != "city":
            continue
        airports = []
        for later in suggestions[index + 1 :]:
            if later.kind == "city":
                break
            if later.kind == "airport" and later.city == suggestion.city:
                airports.append(later.id)
        return CashPlace(
            city_code=suggestion.id, name=suggestion.name, city_airports=tuple(airports)
        )
    return None


def _and(items: tuple[str, ...]) -> str:
    if len(items) <= 2:
        return " and ".join(items)
    return ", ".join(items[:-1]) + f" and {items[-1]}"


def _apply(draft: CashDraft, entry: dict) -> CashDraft:
    name = entry["field"]
    value = entry.get("value")
    if name in PLACE_FIELDS:
        airports = tuple(dict.fromkeys(airport(a) for a in entry["airports"]))
        if not airports:
            raise ValueError("no airports")
        return _with_place_words(
            replace(draft, **{name: CashPlace(airports=airports)}), name, None
        )
    if name in ("leave_no_earlier_than", "arrive_by"):
        return replace(draft, **{name: date.fromisoformat(str(value))})
    if name == "arrive_by_stretch_days":
        return replace(draft, arrive_by_stretch_days=whole(value))
    if name == "travelers":
        return replace(
            draft,
            party=Party(
                adults=whole(entry.get("adults") or 0),
                children=whole(entry.get("children") or 0),
                infants_in_seat=whole(entry.get("infants_in_seat") or 0),
                infants_on_lap=whole(entry.get("infants_on_lap") or 0),
            ),
        )
    if name == "acceptable_cabins":
        cabins = tuple(dict.fromkeys(Cabin(v) for v in value))
        return replace(draft, acceptable_cabins=cabins or None)
    if name == "cash_limit":
        return replace(draft, cash_limit_usd=None if value is None else whole(value))
    if name == "max_stops":
        return replace(draft, max_stops=whole(value))
    if name == "airlines":
        airlines = []
        for raw in value:
            code = " ".join(str(raw).upper().split())
            airlines.append(_ALLIANCES.get(code, code))
        return replace(draft, airlines=tuple(dict.fromkeys(airlines)))
    if name == "avoid_connections":
        return replace(
            draft, avoid_connections=tuple(dict.fromkeys(airport(a) for a in value))
        )
    if name == "every_other_day":
        if not isinstance(value, bool):
            raise TypeError(value)
        return replace(draft, every_other_day=value)
    if name == "preferences":
        return replace(
            draft, preferences=tuple(str(p).strip() for p in value if str(p).strip())
        )
    raise KeyError(name)
