"""The chat thread where the Planner writes a Brief: the prompt, follow-up
questions only where needed, a Brief card of exact values, and Approve.

The split of work is strict:

- The model only reads the Planner's words into values (`extraction_prompt`)
  and phrases the questions code chose (`question_prompt`).
- Code decides what is still missing (`missing`), refuses any value the
  Planner didn't actually give (`apply_extraction`), builds the Brief and its
  card, and approval goes through the Brief's own validation.

One thread per Brief: the thread's ID is the Brief's ID, the ID the chat
API's `/briefs/{id}` routes take. A thread is a list of messages of a few
kinds (`MessageKind`). Later kinds (Proposals, Stretch questions, Booked,
Pause, Resume) are added as new kinds with their own optional fields on `Message`.
"""

import json
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from enum import Enum

from travel_scout.cash_proposals import CashDay, CheapestPick
from travel_scout.brief import (
    BookingGroup,
    Brief,
    Cabin,
    CardProgram,
    CashLimit,
    PointsLimit,
    Reach,
)
from travel_scout.cash_chat import CashDraft
from travel_scout.cash_chat import FIELDS_HELP as CASH_FIELDS_HELP
from travel_scout.cash_chat import title as cash_title
from travel_scout.chat_values import Ask, CardRow, airport as _airport, normal as _normal
from travel_scout.chat_values import stated as _stated
from travel_scout.chat_values import whole as _whole
from travel_scout.codec import encode
from travel_scout.proposal import ProposalView
from travel_scout.proposal_days import DayView
from travel_scout.picks_view import NO_PICKS_VIEW, PicksView

logger = logging.getLogger(__name__)

REACH_FIELDS = ("origin_reach", "destination_reach")

# --- The draft -------------------------------------------------------------


@dataclass(frozen=True)
class GroupDraft:
    """A Booking Group as far as the Planner has said. None means not said yet."""

    travelers: tuple[str, ...]
    card_programs: frozenset[CardProgram] | None = None
    acceptable_cabins: tuple[Cabin, ...] | None = None  # in order of preference

    @property
    def label(self) -> str:
        return " & ".join(self.travelers)


@dataclass(frozen=True)
class BriefDraft:
    """Every value the Planner has given so far. None means not given yet."""

    booking_groups: tuple[GroupDraft, ...] = ()
    origin: str | None = None
    leave_no_earlier_than: date | None = None
    destination: str | None = None
    arrive_by: date | None = None
    points_limits: Mapping[Cabin, int] = field(default_factory=dict)
    points_stretches: Mapping[Cabin, int] = field(default_factory=dict)
    cash_limit_usd: int | None = None
    cash_stretch_usd: int = 0
    arrive_by_stretch_days: int = 0
    origin_reach: Reach | None = None
    destination_reach: Reach | None = None
    preferences: tuple[str, ...] = ()
    # Words the Planner used for other airports ("another European hub", "a
    # bigger airport nearby") that have no usable airports yet, by Reach
    # field. Each is asked about.
    reach_words: Mapping[str, str] = field(default_factory=dict)

    @property
    def accepted_cabins(self) -> list[Cabin]:
        """Cabins some Booking Group accepts, in the Brief's cabin order."""
        accepted = {
            cabin for g in self.booking_groups for cabin in (g.acceptable_cabins or ())
        }
        return [cabin for cabin in Cabin if cabin in accepted]


def missing(draft: BriefDraft) -> list[Ask]:
    """Every required value not given yet, in the order the thread asks."""
    found = []
    if not draft.booking_groups:
        found.append(Ask("booking_groups"))
    for name in ("origin", "leave_no_earlier_than", "destination", "arrive_by"):
        if getattr(draft, name) is None:
            found.append(Ask(name))
    for group in draft.booking_groups:
        if not group.acceptable_cabins:
            found.append(Ask("acceptable_cabins", group.label))
        if not group.card_programs:
            found.append(Ask("card_programs", group.label))
    for cabin in draft.accepted_cabins:
        if cabin not in draft.points_limits:
            found.append(Ask("points_limit", cabin.value))
    if draft.cash_limit_usd is None:
        found.append(Ask("cash_limit"))
    for name in REACH_FIELDS:
        if name in draft.reach_words:
            found.append(Ask(name, draft.reach_words[name]))
    return found


def brief_from(draft: BriefDraft, owner_id: str) -> Brief:
    """The Brief a complete draft describes. Only call when nothing is missing."""
    return Brief(
        owner_id=owner_id,
        booking_groups=tuple(
            BookingGroup(
                travelers=g.travelers,
                card_programs=g.card_programs or frozenset(),
                acceptable_cabins=g.acceptable_cabins or (),
            )
            for g in draft.booking_groups
        ),
        origin=draft.origin or "",
        leave_no_earlier_than=draft.leave_no_earlier_than,
        destination=draft.destination or "",
        arrive_by=draft.arrive_by,
        points_limits={
            cabin: PointsLimit(points, stretch=draft.points_stretches.get(cabin, 0))
            for cabin, points in sorted(
                draft.points_limits.items(), key=lambda kv: list(Cabin).index(kv[0])
            )
        },
        cash_limit=CashLimit(draft.cash_limit_usd, stretch_usd=draft.cash_stretch_usd),
        arrive_by_stretch_days=draft.arrive_by_stretch_days,
        origin_reach=draft.origin_reach,
        destination_reach=draft.destination_reach,
        preferences=draft.preferences,
    )


# --- Messages and the thread ----------------------------------------------


class BriefKind(Enum):
    AWARD = "award"  # seats paid with points, from seats.aero
    CASH = "cash"  # cash fares, from Google Flights


class MessageKind(Enum):
    PLANNER = "planner"  # what the Planner wrote
    QUESTION = "question"  # Travel Scout asks for missing values
    BRIEF_CARD = "brief card"  # exact values of one Brief version, to approve
    APPROVED = "approved"  # a version was approved and runs
    NOT_APPROVED = "not approved"  # approval refused, with reasons
    NOTE = "note"  # anything else Travel Scout says
    STRETCH_QUESTION = "stretch question"  # asks to go past a Stretch
    ENDED = "ended"  # the Planner tapped Booked
    PAUSED = "paused"  # the Planner tapped Pause
    RESUMED = "resumed"  # the Planner tapped Resume
    NOT_RESUMED = "not resumed"  # Resume refused, with reasons
    PROPOSALS = "proposals"  # an alert email went out; says what changed


class StretchAnswer(Enum):
    YES = "yes"
    NO = "no"


@dataclass(frozen=True)
class StretchQuestion:
    """Travel Scout asks to let one cabin's Points Limit bend past its
    Stretch, up to `points_per_seat`. Stored apart from the thread, so the
    job that asks never writes the thread the chat writes; the thread shows
    it after its first `thread_position` messages."""

    number: int  # 1, 2, ... within the Brief
    cabin: Cabin
    points_per_seat: int  # how far it asks to go
    limit_points: int  # the Points Limit when asked
    limit_stretch: int  # its Stretch when asked
    flight: str  # the flight that would fit, as its flight line
    asked_at: datetime
    thread_position: int
    answer: StretchAnswer | None = None
    answered_at: datetime | None = None

    @property
    def text(self) -> str:
        stretch = (
            f"a Stretch up to {self.limit_points + self.limit_stretch:,}"
            if self.limit_stretch
            else "no Stretch"
        )
        return (
            f"No Proposal fits the Brief yet. {self.flight} would fit if "
            f"{self.cabin.value} went up to {self.points_per_seat:,} points per "
            f"seat. Its Points Limit is {self.limit_points:,} with {stretch}. "
            f"May I go up to {self.points_per_seat:,}? Until you answer, I keep "
            "searching within the current limits."
        )


@dataclass(frozen=True)
class BriefCard:
    """A Brief version's exact values, as the Planner approves them."""

    version: int
    rows: tuple[CardRow, ...]


@dataclass(frozen=True)
class Message:
    kind: MessageKind
    text: str
    at: datetime
    asks: tuple[Ask, ...] = ()  # QUESTION
    card: BriefCard | None = None  # BRIEF_CARD
    version: int | None = None  # APPROVED, NOT_APPROVED
    reasons: tuple[str, ...] = ()  # NOT_APPROVED
    stretch: StretchQuestion | None = None  # STRETCH_QUESTION


@dataclass(frozen=True)
class Thread:
    """One Brief's chat, as stored. `card_version` is the version of the
    latest Brief card, or None before the first. `kind` is None until the
    model reads which kind of Brief the Planner wants; `draft` holds an
    award Brief's values and `cash` a Cash Brief's."""

    owner_id: str
    messages: tuple[Message, ...]
    draft: BriefDraft = field(default_factory=BriefDraft)
    card_version: int | None = None
    kind: BriefKind | None = None
    cash: CashDraft = field(default_factory=CashDraft)

    @property
    def brief_kind(self) -> BriefKind | None:
        """The kind of Brief. Threads stored before Cash Briefs have no kind
        and are award Briefs once they hold any value."""
        if self.kind is None and (self.card_version is not None or self.draft != BriefDraft()):
            return BriefKind.AWARD
        return self.kind

    @property
    def planner_words(self) -> str:
        """Everything the Planner has written in the thread, one message a line."""
        return "\n".join(m.text for m in self.messages if m.kind == MessageKind.PLANNER)

    def add(self, *messages: Message) -> "Thread":
        return replace(self, messages=self.messages + messages)

    @property
    def last_question(self) -> Message | None:
        for message in reversed(self.messages):
            if message.kind == MessageKind.QUESTION:
                return message
        return None


# --- The Brief card ---------------------------------------------------------


def card_rows(brief: Brief) -> tuple[CardRow, ...]:
    """Every value of the Brief, exactly, one row each."""
    rows = []
    for number, group in enumerate(brief.booking_groups, start=1):
        cards = ", ".join(sorted(c.value for c in group.card_programs))
        cabins = ", then ".join(c.value for c in group.acceptable_cabins)
        rows.append(
            CardRow(
                f"Booking Group {number}",
                f"{group.label}; cards: {cards}; cabins: {cabins}",
            )
        )
    rows.append(
        CardRow("From", f"{brief.origin}, leaving no earlier than {brief.leave_no_earlier_than}")
    )
    arrive = f"{brief.destination}, arriving by {brief.arrive_by}"
    if brief.arrive_by_stretch_days:
        arrive += f" (Stretch {brief.arrive_by_stretch_days} days)"
    rows.append(CardRow("To", arrive))
    for cabin, limit in brief.points_limits.items():
        value = f"{limit.points:,} points per seat"
        if limit.stretch:
            value += f", Stretch up to {limit.points + limit.stretch:,}"
        rows.append(CardRow(f"Points Limit, {cabin.value}", value))
    cash = f"${brief.cash_limit.usd:,} for all Travelers"
    if brief.cash_limit.stretch_usd:
        cash += f", Stretch up to ${brief.cash_limit.usd + brief.cash_limit.stretch_usd:,}"
    rows.append(CardRow("Cash Limit", cash))
    rows.append(CardRow("Reach at the start", _reach(brief.origin, brief.origin_reach)))
    rows.append(
        CardRow("Reach at the destination", _reach(brief.destination, brief.destination_reach))
    )
    rows.append(CardRow("Preferences", "; ".join(brief.preferences) or "none"))
    return tuple(rows)


def _reach(airport: str, reach: Reach | None) -> str:
    if reach is None:
        return f"none ({airport} only)"
    return f"{reach.description}: {', '.join(sorted(reach.airports))}"


# --- What the model is asked -------------------------------------------------

FIELDS_HELP = """\
Fields you may fill, one entry each in "values". Every entry needs "quote":
the Planner's exact words in the new message that give the value.
- {"field": "booking_groups", "groups": [{"travelers": ["Name", ...]}, ...]}
  How the Travelers split into Booking Groups (people who book together with
  their own points). Give the whole split; it replaces the current one.
- {"field": "card_programs", "travelers": ["Name", ...] or "all",
   "value": ["Chase" | "Amex" | "Capital One", ...]}
  The card programs a Booking Group holds (name any of its Travelers).
- {"field": "acceptable_cabins", "travelers": ["Name", ...] or "all",
   "value": ["economy" | "premium economy" | "business" | "first", ...]}
  Cabins the group will fly in, most preferred first.
- {"field": "origin" | "destination", "value": "IATA airport code"}
- {"field": "leave_no_earlier_than" | "arrive_by", "value": "YYYY-MM-DD"}
- {"field": "arrive_by_stretch_days", "value": days}
  Only days past arrive_by that the Planner says they'd still accept landing
  ("by the 19th, but the 21st works if we must" is 2). Days between
  leave_no_earlier_than and arrive_by are never a Stretch: extending the trip
  or leaving later up to arrive_by is the window itself.
  "to LAX by 7/19; our trip ends 7/17, we can extend it by up to 2 days" is
  leave_no_earlier_than 7/17 and arrive_by 7/19, with no arrive_by_stretch_days.
  "a Stretch of 0 days" is 0.
- {"field": "points_limit", "cabin": "<cabin>", "value": points per seat}
- {"field": "points_stretch_up_to", "cabin": "<cabin>", "value": points per seat}
  The most points per seat the Planner would pay with the Stretch: the top of
  a range or an "up to" amount, never the difference.
  "60k-70k" is points_limit 60000 and points_stretch_up_to 70000.
  "60k, could stretch 10k" is points_limit 60000 and points_stretch_up_to 70000.
- {"field": "cash_limit", "value": US dollars for all Travelers}
- {"field": "cash_stretch_up_to", "value": US dollars for all Travelers}
  The most cash with the Stretch, read the same way: "$2,500, up to $2,800"
  is cash_limit 2500 and cash_stretch_up_to 2800.
- {"field": "origin_reach" | "destination_reach", "description": "...",
   "airports": ["IATA", ...]}  Other airports the award flight may start
  (origin_reach) or end (destination_reach) at. When the Planner describes
  them in plain words ("another European hub", "a US hub and connect to LA",
  "London or Paris"), propose the concrete IATA airports those words mean:
  "description" is the Planner's own words, "quote" is where they said it,
  and "airports" are your proposed codes. The Planner sees and edits them
  before anything runs, so propose them rather than leaving the Reach out.
  An airport the trip would reach from the starting point before the award
  flight is origin_reach ("from another European hub" when the trip starts in
  Nice, "or from Seattle" when it starts in Portland). An airport the award flight lands at before connecting on to the
  destination is destination_reach ("fly into another US hub and connect to
  LA"). If you can't name airports, list the words under "vague" with the
  Reach field; never drop them.
- {"field": "origin_reach" | "destination_reach", "add": ["IATA", ...],
   "remove": ["IATA", ...]}  Changes airports in the current Reach
  ("add LGW", "drop MAD").
- {"field": "origin_reach" | "destination_reach", "value": "none"}  The
  Planner no longer wants other airports at that end.
- {"field": "preferences", "value": ["...", ...]}  Order-only preferences,
  such as "no red-eyes". Give the whole list; it replaces the current one."""


def draft_for_model(draft: BriefDraft) -> dict:
    """The draft as the model reads it: each Stretch as the top it bends to,
    in the same terms the model is asked to answer in (FIELDS_HELP)."""
    shown = encode(draft)
    del shown["points_stretches"], shown["cash_stretch_usd"]
    shown["points_stretch_up_to"] = [
        [cabin.value, draft.points_limits[cabin] + stretch]
        for cabin, stretch in draft.points_stretches.items()
        if stretch and cabin in draft.points_limits
    ]
    shown["cash_stretch_up_to"] = (
        draft.cash_limit_usd + draft.cash_stretch_usd
        if draft.cash_stretch_usd and draft.cash_limit_usd is not None
        else None
    )
    return shown


def extraction_prompt(
    draft: BriefDraft, last_question: str | None, text: str, today: date
) -> str:
    return "\n".join(
        [
            "You read a Planner's chat message into values for a one-way award "
            "flight Brief. You never decide what is missing and never ask "
            "anything; you only report values the Planner stated.",
            "",
            "Rules:",
            "- Only values the new message states exactly. Never guess, "
            "estimate or fill in a typical value.",
            '- Vague words ("a good deal", "cheap", "soon", "not too many '
            'points") are not values. List them under "vague" with the field '
            "they were about, and give no value for that field.",
            "- A value already in the current draft needs no entry unless the "
            "message changes it.",
            "",
            FIELDS_HELP,
            "",
            f"Today: {today}",
            f"Current draft: {json.dumps(draft_for_model(draft))}",
            f"Travel Scout last asked: {last_question or '(nothing yet)'}",
            f"New message from the Planner: {text}",
            "",
            "Reply with JSON only, in this form:",
            '{"values": [...], "vague": [{"field": "...", "words": "..."}]}',
        ]
    )


KIND_QUESTION = "Is this for award seats paid with points, or for cash fares?"


def kind_and_values_prompt(text: str, today: date) -> str:
    """Asks which kind of Brief the Planner wants and, for that kind, the
    values they stated. `text` is everything the Planner has written."""
    return "\n".join(
        [
            "You read a Planner's chat messages for a one-way flight Brief. "
            "There are two kinds of Brief:",
            '- "award": seats paid with points or miles (award seats, Points '
            "Limits, card programs).",
            '- "cash": fares paid in cash, searched on Google Flights (cash '
            "fares, ticket prices).",
            'First give "kind": "award" or "cash" only when the Planner\'s words '
            'say which; otherwise "unclear". Never guess. Then, for that kind '
            "only, report values the Planner stated. You never decide what is "
            "missing and never ask anything.",
            "",
            "Rules:",
            "- Only values the messages state exactly. Never guess, estimate or "
            "fill in a typical value.",
            '- Vague words ("a good deal", "cheap", "soon") are not values. List '
            'them under "vague" with the field they were about, and give no '
            "value for that field.",
            "",
            "Award Brief fields:",
            FIELDS_HELP,
            "",
            "Cash Brief fields:",
            CASH_FIELDS_HELP,
            "",
            f"Today: {today}",
            f"Messages from the Planner so far:\n{text}",
            "",
            "Reply with JSON only, in this form:",
            '{"kind": "award" | "cash" | "unclear", "values": [...], '
            '"vague": [{"field": "...", "words": "..."}]}',
        ]
    )


def cash_extraction_prompt(
    draft: CashDraft, last_question: str | None, text: str, today: date
) -> str:
    return "\n".join(
        [
            "You read a Planner's chat message into values for a one-way Cash "
            "Brief: cash fares searched on Google Flights. You never decide what "
            "is missing and never ask anything; you only report values the "
            "Planner stated.",
            "",
            "Rules:",
            "- Only values the new message states exactly. Never guess, "
            "estimate or fill in a typical value.",
            '- Vague words ("cheap", "soon", "a good price") are not values. '
            'List them under "vague" with the field they were about, and give '
            "no value for that field.",
            "- A value already in the current draft needs no entry unless the "
            "message changes it.",
            "",
            CASH_FIELDS_HELP,
            "",
            f"Today: {today}",
            f"Current draft: {json.dumps(encode(draft))}",
            f"Travel Scout last asked: {last_question or '(nothing yet)'}",
            f"New message from the Planner: {text}",
            "",
            "Reply with JSON only, in this form:",
            '{"values": [...], "vague": [{"field": "...", "words": "..."}]}',
        ]
    )


def read_kind(reply: str) -> BriefKind | None:
    """The kind the model read, or None if it said unclear or nothing."""
    start, end = reply.find("{"), reply.rfind("}")
    try:
        data = json.loads(reply[start : end + 1]) if start >= 0 else None
    except json.JSONDecodeError:
        return None
    kind = data.get("kind") if isinstance(data, dict) else None
    try:
        return BriefKind(kind)
    except ValueError:
        return None


QUESTIONS = {
    "booking_groups": "Who are the Travelers, and how do they split into "
    "Booking Groups (who books together with their own points)?",
    "origin": "Where does the trip start (city or airport)?",
    "leave_no_earlier_than": "What's the earliest date you can leave?",
    "destination": "Where does the trip end (city or airport)?",
    "arrive_by": "What date do you need to arrive by?",
    "acceptable_cabins": "Which cabins will {about} fly in, in order of preference?",
    "card_programs": "Which card programs (Chase, Amex, Capital One) do {about} hold?",
    "points_limit": "What's the most points per seat you'd pay in {about}?",
    "cash_limit": "What's the most cash for all Travelers together, covering "
    "taxes, fees and getting to and from the flights?",
    "origin_reach": 'Which airports count as "{about}" at the start of the trip?',
    "destination_reach": 'Which airports count as "{about}" at the end of the trip?',
}


def question_text(ask: Ask) -> str:
    """The code's own wording for one ask."""
    text = QUESTIONS[ask.field].format(about=ask.about)
    if ask.vague_words and ask.field not in REACH_FIELDS:
        text = f'You said "{ask.vague_words}". ' + text
    return text


def default_question(found: list[Ask], wording=question_text) -> str:
    """The question message when the model doesn't phrase one. `wording` is
    the kind of Brief's own wording for one ask."""
    if len(found) == 1:
        return wording(found[0])
    return "A few things before I can write the Brief:\n" + "\n".join(
        f"- {wording(ask)}" for ask in found
    )


def question_prompt(
    found: list[Ask], text: str, wording=question_text, search: str = "an award flight search"
) -> str:
    return "\n".join(
        [
            f"You are Travel Scout, helping a Planner write a Brief for {search}. "
            "Ask the Planner, in one short friendly chat "
            "message, exactly these questions and nothing else. Don't "
            "suggest values or answers.",
            "",
            *[f"- {wording(ask)}" for ask in found],
            "",
            f"The Planner just wrote: {text}",
            "",
            "Reply with the message text only.",
        ]
    )


# --- Reading the model's reply ----------------------------------------------


class UnreadableReply(ValueError):
    """The model's reply wasn't the JSON asked for."""


_NUMERIC = {
    "points_limit",
    "points_stretch_up_to",
    "cash_limit",
    "cash_stretch_up_to",
    "arrive_by_stretch_days",
    "leave_no_earlier_than",
    "arrive_by",
}


def read_extraction(reply: str) -> tuple[list[dict], list[dict]]:
    """The values and vague words in the model's reply."""
    start, end = reply.find("{"), reply.rfind("}")
    try:
        data = json.loads(reply[start : end + 1]) if start >= 0 else None
    except json.JSONDecodeError:
        data = None
    if not isinstance(data, dict):
        # The reason only: the reply may quote the Planner's words.
        raise UnreadableReply(
            f"the model's reply ({len(reply)} characters) held no JSON object"
        )
    values = [v for v in data.get("values") or [] if isinstance(v, dict)]
    vague = [v for v in data.get("vague") or [] if isinstance(v, dict)]
    return values, vague


def stated(entry: dict, message: str) -> bool:
    """Whether the Planner's message holds the entry's quote, and, for a number
    or date, whether the quote has one in it. Guards against guesses."""
    return _stated(entry, message, numeric=_NUMERIC)


class StretchRefused(ValueError):
    """A Stretch top code can't use. The text tells the Planner why."""


_STRETCH_TOPS = ("points_stretch_up_to", "cash_stretch_up_to")


def apply_extraction(
    draft: BriefDraft,
    values: list[dict],
    message: str,
    vague: list[dict] = (),
    notes: list[str] | None = None,
) -> BriefDraft:
    """The draft with every value the Planner stated. Anything not stated in
    the message, or not a valid value, is left out. Reach words the Planner
    used without usable airports are kept in `reach_words`, so they're asked
    about instead of dropped.

    A Stretch comes as the top it may bend to and is kept as the difference
    from its limit, so limits are read first. A top below its limit, or with
    no limit yet, is left out and a note for the Planner added to `notes`."""
    set_now = set()
    # Stable: limits first, then Stretch tops, each in the model's order.
    values = sorted(values, key=lambda entry: entry.get("field") in _STRETCH_TOPS)
    for entry in values:
        if entry.get("field") in REACH_FIELDS:
            draft = _apply_reach(draft, entry, message)
            set_now.add(entry["field"])
            continue
        if not stated(entry, message):
            continue
        try:
            draft = _apply(draft, entry)
        except StretchRefused as refused:
            logger.warning("%s refused: below its limit or no limit", entry["field"])
            if notes is not None:
                notes.append(str(refused))
        except (KeyError, TypeError, ValueError, AttributeError):
            continue  # not a value code can use; the ask stays open
    for entry in vague:
        name, words = entry.get("field"), str(entry.get("words") or "").strip()
        if name in REACH_FIELDS and name not in set_now and _in(words, message):
            # No content in the log: the words are the Planner's.
            logger.warning("%s refused: vague words, no airports", name)
            draft = _with_reach_words(draft, name, words)
    return draft


def _in(words: str, message: str) -> bool:
    return bool(_normal(words)) and _normal(words) in _normal(message)


def _with_reach_words(draft: BriefDraft, name: str, words: str | None) -> BriefDraft:
    pending = {k: v for k, v in draft.reach_words.items() if k != name}
    if words:
        pending[name] = words
    return replace(draft, reach_words=pending)


def _apply_reach(draft: BriefDraft, entry: dict, message: str) -> BriefDraft:
    """A Reach entry: the Planner's words with the airports the model proposed
    for them. The airports needn't be in the message; the words must be. A
    refused entry is logged without content and, where the Planner's words
    are known, asked about."""
    name = entry["field"]
    if not stated(entry, message):
        logger.warning("%s refused: quote not in the message", name)
        return draft
    quote = str(entry["quote"]).strip()
    current: Reach | None = getattr(draft, name)
    pending = draft.reach_words.get(name)
    description = str(entry.get("description") or "").strip()
    if not (_in(description, message) or (pending and _normal(description) == _normal(pending))):
        description = pending or (current.description if current else quote)
    if str(entry.get("value") or "").strip().lower() == "none":
        return _with_reach_words(replace(draft, **{name: None}), name, None)
    try:
        if "airports" in entry:
            airports = frozenset(_airport(a) for a in entry["airports"] or ())
        else:
            base = current.airports if current else frozenset()
            added = frozenset(_airport(a) for a in entry.get("add") or ())
            removed = frozenset(_airport(a) for a in entry.get("remove") or ())
            airports = (base | added) - removed
    except (TypeError, ValueError):
        logger.warning("%s refused: invalid airport code", name)
        return _with_reach_words(draft, name, description)
    if not airports:
        logger.warning("%s refused: no airports", name)
        return _with_reach_words(draft, name, description)
    return _with_reach_words(replace(draft, **{name: Reach(description, airports)}), name, None)


def reach_notes(old: BriefDraft, new: BriefDraft) -> list[str]:
    """What the thread says about each Reach this message changed, so the
    Planner sees the exact airports read from their words."""
    notes = []
    for name, end, airport in (
        ("origin_reach", "the start", new.origin),
        ("destination_reach", "the destination", new.destination),
    ):
        reach = getattr(new, name)
        if reach == getattr(old, name):
            continue
        if reach is None:
            notes.append(f"Reach at {end}: none now, so only {airport or 'that airport'}.")
        else:
            notes.append(
                f'Reach at {end}: I read "{reach.description}" as '
                f"{', '.join(sorted(reach.airports))}. Say if you'd add or remove any."
            )
    return notes


def _apply(draft: BriefDraft, entry: dict) -> BriefDraft:
    name = entry["field"]
    value = entry.get("value")
    if name == "booking_groups":
        old = {frozenset(g.travelers): g for g in draft.booking_groups}
        groups = []
        for group in entry["groups"]:
            travelers = tuple(str(t).strip() for t in group["travelers"] if str(t).strip())
            if not travelers:
                raise ValueError("empty group")
            kept = old.get(frozenset(travelers))
            groups.append(kept if kept else GroupDraft(travelers))
        return replace(draft, booking_groups=tuple(groups))
    if name in ("card_programs", "acceptable_cabins"):
        if name == "card_programs":
            new = {"card_programs": frozenset(CardProgram(v) for v in value) or None}
        else:
            cabins = tuple(dict.fromkeys(Cabin(v) for v in value))
            new = {"acceptable_cabins": cabins or None}
        who = entry.get("travelers")
        names = None if who == "all" else {str(t).strip() for t in who}
        groups = tuple(
            replace(g, **new) if names is None or names & set(g.travelers) else g
            for g in draft.booking_groups
        )
        return replace(draft, booking_groups=groups)
    if name in ("origin", "destination"):
        return replace(draft, **{name: _airport(value)})
    if name in ("leave_no_earlier_than", "arrive_by"):
        return replace(draft, **{name: date.fromisoformat(str(value))})
    if name == "arrive_by_stretch_days":
        return replace(draft, arrive_by_stretch_days=_whole(value))
    if name == "points_limit":
        cabin = Cabin(entry["cabin"])
        return replace(draft, points_limits={**draft.points_limits, cabin: _whole(value)})
    if name == "points_stretch_up_to":
        cabin = Cabin(entry["cabin"])
        top = _whole(value)
        limit = draft.points_limits.get(cabin)
        if limit is None or top < limit:
            below = f", which is below its Points Limit of {limit:,}" if limit else ""
            raise StretchRefused(
                f"Stretch on {cabin.value}: I read up to {top:,} points per seat"
                f"{below or ' with no Points Limit yet'}, so I left the Stretch "
                "out. Say the most you'd pay with the Stretch."
            )
        return replace(
            draft, points_stretches={**draft.points_stretches, cabin: top - limit}
        )
    if name == "cash_limit":
        return replace(draft, cash_limit_usd=_whole(value))
    if name == "cash_stretch_up_to":
        top = _whole(value)
        limit = draft.cash_limit_usd
        if limit is None or top < limit:
            below = f", which is below the Cash Limit of ${limit:,}" if limit else ""
            raise StretchRefused(
                f"Stretch on the Cash Limit: I read up to ${top:,}"
                f"{below or ' with no Cash Limit yet'}, so I left the Stretch "
                "out. Say the most you'd pay with the Stretch."
            )
        return replace(draft, cash_stretch_usd=top - limit)
    if name == "preferences":
        return replace(
            draft, preferences=tuple(str(p).strip() for p in value if str(p).strip())
        )
    raise KeyError(name)


def with_vague_words(found: list[Ask], vague: list[dict]) -> list[Ask]:
    """Each ask with the vague words the Planner used for its field, if any."""
    words = {}
    for entry in vague:
        if entry.get("field") and entry.get("words"):
            words.setdefault(str(entry["field"]), str(entry["words"]))
    return [replace(ask, vague_words=words.get(ask.field, "")) for ask in found]


# --- What the thread shows --------------------------------------------------


class ThreadStatus(Enum):
    DRAFTING = "drafting"  # no Brief card yet
    WAITING_FOR_APPROVAL = "waiting for approval"  # a card, never approved
    RUNNING = "running"  # an approved version runs
    PAUSED = "paused"  # approved, but the Planner paused it
    ENDED = "ended"


@dataclass(frozen=True)
class ThreadView:
    """A thread as the Planner sees it."""

    thread_id: str
    owner_id: str
    title: str
    status: ThreadStatus
    messages: tuple[Message, ...]
    approved_version: int | None  # the version that runs, if any
    pending_version: int | None  # a newer card waiting for Approve, if any
    calls_a_day: int  # the Brief's share of the daily call budget
    calls_used_today: int
    ended_because: str | None = None
    # An award Brief's last build couldn't check everything, so its list may change.
    last_build_short: bool = False
    proposals: tuple[ProposalView, ...] = ()  # the Brief's current list, best first
    days: tuple[DayView, ...] = ()  # the same Proposals by day, then hub
    picks: PicksView = NO_PICKS_VIEW  # Fewest points and Least cash, shown above the list
    cash_days: tuple[CashDay, ...] = ()  # a Cash Brief's Proposals by day, then cabin
    cash_pick: CheapestPick | None = None  # a Cash Brief's Cheapest, shown above the list


def title_of(thread: Thread) -> str:
    if thread.brief_kind == BriefKind.CASH and (title := cash_title(thread.cash)):
        return title
    draft = thread.draft
    if draft.origin and draft.destination:
        title = f"{draft.origin} to {draft.destination}"
        return f"{title} by {draft.arrive_by}" if draft.arrive_by else title
    first = thread.messages[0].text if thread.messages else "New Brief"
    return first if len(first) <= 60 else first[:57] + "..."
