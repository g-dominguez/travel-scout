"""In-memory fakes for every port, for tests and local runs. No network."""

from collections import deque
from datetime import date, datetime, timedelta
from decimal import Decimal

from travel_scout.alerts import AlertHistory
from travel_scout.brief import BriefHistory
from travel_scout.chat import StretchQuestion, Thread
from travel_scout.ports import (
    AwardSearch,
    AwardSeat,
    AwardSourceError,
    CashFareError,
    CashFareResult,
    CashResult,
    CashSearchRecord,
    PlaceLookupError,
    PlaceSuggestion,
    Email,
    Fare,
    FoundSeats,
    PositioningPriceError,
    ModelError,
    Price,
    SearchPicks,
    SchedulesError,
    SearchRecord,
    SpendMeterError,
)
from travel_scout.proposal import Proposal
from travel_scout.transfer_partners import TransferPartnerList


class FakeAwardSource:
    """Answers searches from a list of made-up seats. Records each search.

    Set `failing` to fail every call, or add (origin, destination) pairs to
    `failing_routes` to fail any search covering them, the way an outage would.
    """

    def __init__(self, seats: list[AwardSeat] | None = None) -> None:
        self._seats = list(seats or [])
        self.searches: list[AwardSearch] = []
        self.failing = False
        self.failing_routes: set[tuple[str, str]] = set()

    def seats_gone(self) -> None:
        """Every seat is taken: later searches find nothing."""
        self._seats = []

    def seats_back(self, seats: list[AwardSeat]) -> None:
        """Seats are found again: later searches find these."""
        self._seats = list(seats)

    def search(self, search: AwardSearch) -> list[AwardSeat]:
        self.searches.append(search)
        if self.failing or any(
            search.covers(origin, destination)
            for origin, destination in self.failing_routes
        ):
            raise AwardSourceError("made-up outage")
        return [
            seat
            for seat in self._seats
            if search.covers(seat.origin, seat.destination)
            and search.first_date <= seat.departs_on <= search.last_date
            and seat.cabin in search.cabins
            and (not search.programs or seat.program in search.programs)
        ]


class FakePositioningPrices:
    """Prices from dictionaries keyed by route and day. Missing means none
    found. Records each call in `calls`. Set `failing` to fail every call."""

    def __init__(
        self,
        fares: dict[tuple, list[Fare]] | None = None,
        stays: dict[tuple, Price] | None = None,
        trains: dict[tuple, Price] | None = None,
    ) -> None:
        self._fares = fares or {}  # (origin, destination, on)
        self._stays = stays or {}  # (airport, check_in, nights)
        self._trains = trains or {}  # (origin, destination)
        self.calls: list[tuple] = []
        self.failing = False

    def _call(self, *call) -> None:
        self.calls.append(call)
        if self.failing:
            raise PositioningPriceError("made-up outage")

    def flight_fares(self, origin, destination, on, travelers) -> list[Fare]:
        self._call("flight_fares", origin, destination, on, travelers)
        return list(self._fares.get((origin, destination, on), []))

    def stay(self, airport, check_in, nights, travelers) -> Price | None:
        self._call("stay", airport, check_in, nights, travelers)
        return self._stays.get((airport, check_in, nights))

    def train_estimate(self, origin, destination) -> Price | None:
        self._call("train_estimate", origin, destination)
        return self._trains.get((origin, destination))


class FakeCashFares:
    """Cash fare results from a dictionary keyed by (origin, destination, on,
    cabin). Missing means a search that found nothing. Records each search in
    `searches` as (origin, destination, on, cabin, party, filters). Set
    `failing` to a CashFareError kind to fail every search that way, or
    append kinds to `fail_next` to fail the next searches one by one;
    `credits_per_search` is what each search, failed or not, reports."""

    def __init__(
        self,
        results: dict[tuple, CashFareResult] | None = None,
        *,
        credits_per_search: int = 5,
        on_credits=lambda credits: None,
    ) -> None:
        self._results = results or {}
        self._credits = credits_per_search
        self._on_credits = on_credits
        self.searches: list[tuple] = []
        self.failing: str | None = None
        self.fail_next: deque[str] = deque()

    def search(
        self, origin, destination, on, cabin, party, *,
        max_stops=None, airlines=(), avoid_connections=(),
    ) -> CashFareResult:
        filters = {
            "max_stops": max_stops,
            "airlines": tuple(airlines),
            "avoid_connections": tuple(avoid_connections),
        }
        self.searches.append((origin, destination, on, cabin, party, filters))
        if self._credits:
            self._on_credits(self._credits)
        if self.fail_next:
            raise CashFareError(self.fail_next.popleft(), "made-up failure")
        if self.failing is not None:
            raise CashFareError(self.failing, "made-up failure")
        found = self._results.get((origin, destination, on, cabin))
        if found is not None:
            return found
        return CashFareResult(
            flights=(),
            price_level=None,
            lowest_price=None,
            search_url="https://www.google.com/travel/flights?tfs=made-up",
            credits=self._credits,
        )


class FakePlaces:
    """Place suggestions from a dictionary keyed by the name looked up.
    Missing means Google suggested nothing. Records each name in `queries`.
    Set `failing` to fail every lookup."""

    def __init__(self, places: dict[str, list[PlaceSuggestion]] | None = None) -> None:
        self._places = places or {}
        self.queries: list[str] = []
        self.failing = False

    def suggest(self, query: str) -> list[PlaceSuggestion]:
        self.queries.append(query)
        if self.failing:
            raise PlaceLookupError("made-up failure")
        return list(self._places.get(query, []))


class FakeModel:
    """Replies with scripted answers in order. Records each prompt.

    Set `failing` to fail every call the way a Bedrock outage would.
    """

    def __init__(self, replies: list[str] | None = None) -> None:
        self._replies = deque(replies or [])
        self.prompts: list[str] = []
        self.failing = False

    def respond(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if self.failing:
            raise ModelError("made-up outage")
        if not self._replies:
            raise AssertionError("FakeModel has no reply left for this prompt")
        return self._replies.popleft()


class FakeMailer:
    """Keeps sent emails in `sent` instead of sending them."""

    def __init__(self) -> None:
        self.sent: list[Email] = []

    def send(self, email: Email) -> None:
        self.sent.append(email)


class FakeClock:
    """A clock that stays put until advanced."""

    def __init__(self, now: datetime) -> None:
        if now.tzinfo is None:
            raise ValueError("FakeClock needs a timezone-aware time")
        self._now = now

    def now(self) -> datetime:
        return self._now

    def advance(self, by: timedelta) -> None:
        self._now += by


class FakeSpendMeter:
    """Reports `spent_usd`. Set `failing` to fail the way an unreadable
    budget would."""

    def __init__(self, spent_usd: Decimal = Decimal(0)) -> None:
        self.spent_usd = spent_usd
        self.failing = False

    def spent_this_month_usd(self) -> Decimal:
        if self.failing:
            raise SpendMeterError("made-up outage")
        return self.spent_usd


class FakeSchedules:
    """Whether the busy jobs are on (None until first turned either way).
    Set `failing` to fail the way an EventBridge outage would. `on_turn_on`
    and `on_turn_off`, if set, run just before the switch takes effect."""

    def __init__(self, on: bool | None = None) -> None:
        self.on = on
        self.failing = False
        self.on_turn_on = None
        self.on_turn_off = None

    def turn_on(self) -> None:
        self._switch(True, self.on_turn_on)

    def turn_off(self) -> None:
        self._switch(False, self.on_turn_off)

    def _switch(self, on: bool, before) -> None:
        if self.failing:
            raise SchedulesError("made-up outage")
        if before is not None:
            before()
        self.on = on


class InMemoryFirecrawlCredits:
    """Firecrawl credits kept per month and per day and use in dictionaries."""

    def __init__(self) -> None:
        self._by_month: dict[str, int] = {}
        self._by_day: dict[tuple[date, str], int] = {}

    def add(self, day: date, use: str, credits: int) -> None:
        month = day.strftime("%Y-%m")
        self._by_month[month] = self._by_month.get(month, 0) + credits
        self._by_day[day, use] = self._by_day.get((day, use), 0) + credits

    def used(self, month: str) -> int:
        return self._by_month.get(month, 0)

    def used_on(self, day: date, use: str) -> int:
        return self._by_day.get((day, use), 0)


class InMemoryStorage:
    def __init__(self) -> None:
        self._briefs: dict[str, BriefHistory] = {}
        self._found: dict[str, dict[AwardSearch, FoundSeats]] = {}
        self._proposals: dict[str, list[Proposal]] = {}
        self._search_records: list[SearchRecord] = []
        self._transfer_partners: TransferPartnerList | None = None
        self._build_inputs: dict[str, object] = {}
        self._builds_short: dict[str, int] = {}
        self._positioning_prices: dict[tuple, tuple[object, datetime]] = {}
        self._search_picks: dict[str, SearchPicks] = {}
        self._alert_histories: dict[str, AlertHistory] = {}
        self._threads: dict[str, Thread] = {}
        self._stretch_questions: dict[str, dict[int, StretchQuestion]] = {}
        self._cash_records: list[CashSearchRecord] = []
        self._cash_results: dict[str, list[CashResult]] = {}
        self._cash_notices: set[tuple[str, str]] = set()

    def add_brief(self, history: BriefHistory) -> str:
        brief_id = f"brief-{len(self._briefs) + 1}"
        self._briefs[brief_id] = history
        return brief_id

    def brief(self, brief_id: str) -> BriefHistory:
        return self._briefs[brief_id]

    def save_brief(self, brief_id: str, history: BriefHistory) -> None:
        self._briefs[brief_id] = history

    def brief_ids(self) -> list[str]:
        return list(self._briefs)

    def save_found_seats(self, brief_id: str, found: FoundSeats) -> None:
        self._found.setdefault(brief_id, {})[found.search] = found

    def drop_found_seats(self, brief_id: str, search: AwardSearch) -> None:
        self._found.get(brief_id, {}).pop(search, None)

    def found_seats(self, brief_id: str) -> list[FoundSeats]:
        return list(self._found.get(brief_id, {}).values())

    def save_proposals(self, brief_id: str, proposals: list[Proposal]) -> None:
        self._proposals[brief_id] = list(proposals)

    def proposals(self, brief_id: str) -> list[Proposal]:
        return list(self._proposals.get(brief_id, []))

    def save_transfer_partners(self, partners: TransferPartnerList) -> None:
        self._transfer_partners = partners

    def transfer_partners(self) -> TransferPartnerList | None:
        return self._transfer_partners

    def record_search(self, record: SearchRecord) -> None:
        self._search_records.append(record)

    def search_records(self, since: datetime) -> list[SearchRecord]:
        return sorted(
            (r for r in self._search_records if r.at >= since), key=lambda r: r.at
        )

    def save_build_inputs(self, brief_id: str, inputs: object) -> None:
        self._build_inputs[brief_id] = inputs

    def build_inputs(self, brief_id: str) -> object | None:
        return self._build_inputs.get(brief_id)

    def save_builds_short(self, brief_id: str, count: int) -> None:
        self._builds_short[brief_id] = count

    def builds_short(self, brief_id: str) -> int:
        return self._builds_short.get(brief_id, 0)

    def save_positioning_price(
        self, key: tuple, value: object, saved_at: datetime
    ) -> None:
        self._positioning_prices[key] = (value, saved_at)

    def positioning_price(self, key: tuple) -> tuple[object, datetime] | None:
        return self._positioning_prices.get(key)

    def save_search_picks(self, brief_id: str, picks: SearchPicks) -> None:
        self._search_picks[brief_id] = picks

    def search_picks(self, brief_id: str) -> SearchPicks | None:
        return self._search_picks.get(brief_id)

    def save_alert_history(self, brief_id: str, history: AlertHistory) -> None:
        self._alert_histories[brief_id] = history

    def alert_history(self, brief_id: str) -> AlertHistory:
        return self._alert_histories.get(brief_id, AlertHistory())

    def add_thread(self, thread: Thread) -> str:
        thread_id = f"thread-{len(self._threads) + 1}"
        self._threads[thread_id] = thread
        return thread_id

    def thread(self, thread_id: str) -> Thread:
        return self._threads[thread_id]

    def save_thread(self, thread_id: str, thread: Thread) -> None:
        self._threads[thread_id] = thread

    def thread_ids(self) -> list[str]:
        return list(self._threads)

    def save_stretch_question(self, brief_id: str, question: StretchQuestion) -> None:
        self._stretch_questions.setdefault(brief_id, {})[question.number] = question

    def stretch_questions(self, brief_id: str) -> list[StretchQuestion]:
        found = self._stretch_questions.get(brief_id, {})
        return [found[number] for number in sorted(found)]

    def record_cash_search(self, record: CashSearchRecord) -> None:
        self._cash_records.append(record)

    def cash_search_records(self, since: datetime) -> list[CashSearchRecord]:
        found = [r for r in self._cash_records if r.at >= since]
        return sorted(found, key=lambda r: r.at)

    def save_cash_result(self, brief_id: str, result: CashResult) -> None:
        self._cash_results.setdefault(brief_id, []).append(result)

    def cash_results(self, brief_id: str) -> list[CashResult]:
        return sorted(self._cash_results.get(brief_id, []), key=lambda r: r.seen_at)

    def add_cash_notice(self, brief_id: str, notice: str) -> bool:
        if (brief_id, notice) in self._cash_notices:
            return False
        self._cash_notices.add((brief_id, notice))
        return True
