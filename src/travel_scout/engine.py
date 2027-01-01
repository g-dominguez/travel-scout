"""The Engine: the one module the scheduled jobs and the chat API call.

It holds no state of its own between calls; everything lives in Storage.
"""

import logging
from collections import Counter
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum
from urllib.parse import urlencode

from travel_scout.alerts import decide_alerts
from travel_scout.cash_alerts import decide_cash_alerts
from travel_scout.proposal_days import group_by_day
from travel_scout.picks_view import NO_PICKS_VIEW, picks_view
from travel_scout import cash_chat
from travel_scout.brief import (
    AnyBrief,
    Brief,
    BriefHistory,
    Cabin,
    CashBrief,
    EndReason,
    InvalidBrief,
    PointsLimit,
    validate,
)
from travel_scout import cash_searches
from travel_scout.cash_proposals import CashProposals, cash_proposals
from travel_scout.cash_allowance import (
    CREDITS_PER_SEARCH,
    DAILY_CASH_CREDITS,
    allowance_refusal,
    credits_a_day,
)
from travel_scout.chat import (
    KIND_QUESTION,
    BriefCard,
    BriefKind,
    Message,
    MessageKind,
    StretchAnswer,
    StretchQuestion,
    Thread,
    ThreadStatus,
    ThreadView,
    UnreadableReply,
    Ask,
    apply_extraction,
    brief_from,
    card_rows,
    cash_extraction_prompt,
    default_question,
    extraction_prompt,
    kind_and_values_prompt,
    missing,
    question_prompt,
    question_text,
    reach_notes,
    read_extraction,
    read_kind,
    title_of,
    with_vague_words,
)
from travel_scout.ports import (
    AwardSearch,
    AwardSeat,
    AwardSource,
    AwardSourceError,
    CashFareError,
    CashFares,
    CashResult,
    CashSearchRecord,
    Clock,
    Email,
    FoundSeats,
    Mailer,
    Model,
    ModelError,
    Outcome,
    PlaceFinder,
    PlaceLookupError,
    PositioningPriceError,
    PositioningPrices,
    Schedules,
    SchedulesError,
    SearchPicks,
    SearchRecord,
    SpendMeter,
    SpendMeterError,
    Storage,
)
from travel_scout.positioning import (
    PositioningPricer,
    SavedPrices,
    choose_positioning,
    default_picks,
)
from travel_scout.proposal import (
    PositioningPart,
    Proposal,
    ProposalView,
    view_of,
)
from travel_scout.proposal import proposal_id as proposal_id_of
from travel_scout.proposal_builder import (
    BuiltProposals,
    build_proposals,
    needs_positioning,
    past_a_stretch,
    with_positioning,
)
from travel_scout.search_picks import check_picks, prompt_for
from travel_scout.spend import CASH, FirecrawlCredits
from travel_scout.transfer_partners import TransferPartnerList

logger = logging.getLogger(__name__)
"""Warnings carry error codes and reasons, never the Planner's words or the
model's replies."""

NO_TRANSFER_PARTNERS = (
    "There is no Transfer Partner list yet, so no Proposals can be built."
)

DAILY_CALLS = 600
"""seats.aero calls a day for all Briefs together. The day resets at midnight UTC."""

MONTHLY_SPEND_CAP_USD = Decimal(25)
"""Bedrock, AWS and Firecrawl together, per calendar month. At the cap the
Engine stops search picks and Proposal building; searches keep running."""


SEARCH_RECORD_SHOWN = timedelta(days=14)
"""How far back the search record is read for search picks and the admin
tool. Storage keeps records longer than this (30 days in DynamoDB)."""

REPEAT_INTERVAL = timedelta(hours=6)
"""The least time before the runner repeats an identical search for a Brief.
seats.aero's cached availability changes slowly, so once every search a Brief
has was made within this time, the Brief makes no call that run and the rest
of its share goes unused. Only calls that got an answer (seats or no seats)
count: a failed call is tried again on the next run."""

LEG_LOOKUPS_KEPT = timedelta(hours=6)
"""How long a connecting leg's award lookup (route, day, cabins) is reused,
within a build and across builds, before it is searched again."""

LEG_CALLS_A_DAY = 150
"""The most of the day's calls connecting-leg award lookups may use, so the
long-haul searches always keep the rest. Past it a leg is priced in cash."""

BUILDS_SHORT_BEFORE_ALERTING = 3
"""Flight alerts wait while the latest build fell short of finishing
Positioning, until this many in a row have; then the latest build's go out."""

RECHECK_REUSE = timedelta(minutes=10)
"""A Proposal opened again this soon after a recheck spends no new call."""

NOT_RECHECKED_ENDED = "Not rechecked: this Brief has ended. These are the seats last seen."
NOT_RECHECKED_PAUSED = "Not rechecked: this Brief is paused. These are the seats last seen."
RECHECK_FAILED = (
    "The recheck call failed, which says nothing about availability. "
    "These are the seats last seen."
)
GONE = (
    "this flight no longer has seats for every Booking Group within the "
    "Brief. These are the seats last seen."
)


@dataclass(frozen=True)
class OpenedProposal:
    """A Proposal the Planner opened: rechecked if it could be, and why not
    if it wasn't."""

    proposal: ProposalView
    rechecked: bool
    note: str


@dataclass(frozen=True)
class CashDay:
    """A Cash Brief's searching today (UTC), as the job summary shows it."""

    tries: int  # cash searches tried today, retries included
    failed: int  # of those, how many failed
    waiting_for_allowance: int  # searches left for tomorrow: the allowance is used up
    credits_used: int  # cash credits all Cash Briefs used today
    no_answer_yesterday: bool  # every try yesterday failed


@dataclass(frozen=True)
class CallShare:
    """A Brief's part of today's calls, as its thread shows it."""

    calls_a_day: int
    used_today: int


class Engine:
    def __init__(
        self,
        *,
        award_source: AwardSource,
        positioning_prices: PositioningPrices,
        model: Model,
        mailer: Mailer,
        clock: Clock,
        storage: Storage,
        spend_meter: SpendMeter,
        planner_email: str,
        app_url: str,
        spend_cap_usd: Decimal = MONTHLY_SPEND_CAP_USD,
        repeat_interval: timedelta = REPEAT_INTERVAL,
        leg_calls_a_day: int = LEG_CALLS_A_DAY,
        schedules: Schedules | None = None,
        places: PlaceFinder | None = None,
        cash_fares: CashFares | None = None,
        firecrawl_credits: FirecrawlCredits | None = None,
    ) -> None:
        """`planner_email` is where alerts and summaries go. `app_url` is
        where the Planner reaches Scout, linked from every email (see
        `thread_link`).
        `spend_cap_usd` is the monthly spend cap (see `spend_cap_reached`).
        `repeat_interval` is the least time between identical searches (see
        `REPEAT_INTERVAL`). `leg_calls_a_day` caps connecting-leg award
        lookups (see `LEG_CALLS_A_DAY`). `schedules` turns the busy jobs on
        and off; None means they are always on, with nothing to switch.
        `places` turns city names in a Cash Brief into Google city codes;
        None means cities can't be looked up, so the chat asks for airports.
        `cash_fares` searches Cash Briefs' fares, within the daily allowance
        read from `firecrawl_credits`; without both, no cash search is made."""
        self._cash_fares = cash_fares
        self._firecrawl_credits = firecrawl_credits
        self._schedules = schedules
        self._places = places
        self._leg_calls_a_day = leg_calls_a_day
        self._award_source = award_source
        self._positioning_prices = positioning_prices
        self._model = model
        self._mailer = mailer
        self._clock = clock
        self._storage = storage
        self._spend_meter = spend_meter
        self._planner_email = planner_email
        self._app_url = app_url.rstrip("/")
        self._spend_cap_usd = spend_cap_usd
        self._repeat_interval = repeat_interval

    def draft(self, brief: Brief) -> str:
        """Store a new Brief as version 1, not yet approved. Returns its ID."""
        return self._storage.add_brief(BriefHistory(brief))

    def approve(self, brief_id: str, version: int) -> bool:
        """Approve a Brief version so it runs, resuming the Brief if it was
        paused. Raises InvalidBrief if it can't, if it was paused and
        "arrive by" has passed, or, for a Cash Brief, if its searches don't
        fit the daily allowance alongside the other running Cash Briefs.
        Once it is saved, turns the
        busy jobs on. Returns whether they are on; if not, the approval
        still counts and the daily check turns them on."""
        history = self._storage.brief(brief_id)
        brief = history.versions[version - 1] if 1 <= version <= len(history.versions) else None
        if history.paused and brief is not None:
            self._check_arrive_by(brief)
        if isinstance(brief, CashBrief) and not validate(brief):
            # Checked before approving, so a refused version is never marked
            # approved. An invalid one is refused below with its reasons.
            self._check_allowance(brief_id, brief)
        was_paused = history.paused
        history.approve(version)
        history.resume()
        self._storage.save_brief(brief_id, history)
        if was_paused:
            self._restart_summary_week(brief_id)
        return self._turn_jobs_on(brief_id)

    def resume(self, brief_id: str) -> bool:
        """Turn a paused Brief back on, then the busy jobs. Raises
        InvalidBrief if "arrive by" has passed or, for a Cash Brief, if its
        searches don't fit the daily allowance (as `approve`). Returns
        whether the jobs are on; if not, the daily check turns them on."""
        history = self._storage.brief(brief_id)
        brief = history.versions[history.approved_version - 1]
        self._check_arrive_by(brief)
        if isinstance(brief, CashBrief):
            self._check_allowance(brief_id, brief)
        history.resume()
        self._storage.save_brief(brief_id, history)
        self._restart_summary_week(brief_id)
        return self._turn_jobs_on(brief_id)

    def _restart_summary_week(self, brief_id: str) -> None:
        """After a resume the next weekly summary is a week away, not due at
        once because the last one is old."""
        alerts = self._storage.alert_history(brief_id)
        if alerts.started is not None:
            self._storage.save_alert_history(
                brief_id, replace(alerts, last_summary=self._clock.now())
            )

    def _check_arrive_by(self, brief: AnyBrief) -> None:
        """Raises InvalidBrief if the Brief's last day has passed."""
        if self._today() > _last_day(brief):
            raise InvalidBrief(
                [f'"Arrive by" has passed (the last day was {_last_day(brief)}).']
            )

    def _check_allowance(self, brief_id: str, brief: CashBrief) -> None:
        """Raises InvalidBrief if the Cash Brief's searches don't fit the
        daily allowance alongside the other running Cash Briefs."""
        others = [
            other
            for other_id, other in self._running_briefs()
            if other_id != brief_id and isinstance(other, CashBrief)
        ]
        refusal = allowance_refusal(brief, others, self._today())
        if refusal:
            raise InvalidBrief(refusal)

    def _turn_jobs_on(self, brief_id: str) -> bool:
        if self._schedules is None:
            return True
        try:
            self._schedules.turn_on()
        except SchedulesError as e:
            logger.warning("Turning the jobs on for Brief %s: %s", brief_id, e)
            return False
        return True

    def booked(self, brief_id: str) -> None:
        """The Planner tapped Booked: the Brief ends and stops searching."""
        self._end(brief_id, EndReason.BOOKED)

    def pause(self, brief_id: str) -> None:
        """Turn the Brief off until it is resumed: no searches, Proposals or
        alerts, and no share of the calls or the cash allowance."""
        history = self._storage.brief(brief_id)
        history.pause()
        self._storage.save_brief(brief_id, history)

    def paused(self, brief_id: str) -> bool:
        """Whether the Planner paused the Brief."""
        return self._storage.brief(brief_id).paused

    def ended_because(self, brief_id: str) -> EndReason | None:
        """Why the Brief ended, or None while it hasn't."""
        return self._storage.brief(brief_id).ended_because

    def _end(self, brief_id: str, reason: EndReason) -> None:
        history = self._storage.brief(brief_id)
        history.end(reason)
        self._storage.save_brief(brief_id, history)

    def call_share(self, brief_id: str) -> CallShare:
        """The Brief's even share of today's calls, and how many it has used.
        Only award Briefs share the calls."""
        running = [running_id for running_id, _ in self._running_award_briefs()]
        calls_a_day = DAILY_CALLS // len(running) if brief_id in running else 0
        used_today = sum(
            1 for record in self._calls_today() if record.brief_id == brief_id
        )
        return CallShare(calls_a_day, used_today)

    def search_record(
        self, brief_id: str, within: timedelta = SEARCH_RECORD_SHOWN
    ) -> list[SearchRecord]:
        """The searches made for the Brief in the last `within` (14 days by
        default) and their outcomes, oldest first."""
        return [
            record
            for record in self._storage.search_records(since=self._clock.now() - within)
            if record.brief_id == brief_id
        ]

    def run_due_searches(self) -> None:
        """One run of the search job: at most one cash search (see
        `cash_searches`), then award searches within the call budget."""
        self._end_briefs_past_arrive_by()
        self._run_cash_search()
        for brief_id, brief in self._running_award_briefs():
            if len(self._calls_today()) >= DAILY_CALLS:
                return
            share = self.call_share(brief_id)
            if share.used_today >= share.calls_a_day:
                continue
            search = self._next_search(brief_id, brief)
            if search is None:
                continue  # every search ran lately; nothing is repeated early
            at = self._clock.now()
            try:
                seats = self._award_source.search(search)
            except AwardSourceError:
                # An outage says nothing about availability: keep the last
                # seats this search found and record the call as failed.
                self._storage.record_search(
                    SearchRecord(brief_id, search, at, outcome=Outcome.FAILED)
                )
                continue
            self._storage.record_search(
                SearchRecord(
                    brief_id,
                    search,
                    at,
                    outcome=Outcome.SEATS if seats else Outcome.NO_SEATS,
                    seats_found=len(seats),
                )
            )
            if seats:
                self._storage.save_found_seats(
                    brief_id, FoundSeats(search, at, tuple(seats))
                )
            else:
                # No seats clears only this search's seats.
                self._storage.drop_found_seats(brief_id, search)
            self._drop_covered(brief_id, search)

    def _run_cash_search(self) -> None:
        if self._cash_fares is None or self._firecrawl_credits is None:
            return
        today = self._today()
        now = self._clock.now()
        briefs = self._running_cash_briefs()
        if not briefs:
            return
        self._say_failed_yesterday(briefs, today)
        records = self._cash_records_today()
        if any(r.failure == CashFareError.OUT_OF_CREDITS for r in records):
            return  # Firecrawl said it is out of credits; wait for tomorrow
        queue = cash_searches.queue(briefs, today)
        due = cash_searches.next_search(queue, records, now)
        if due is None:
            return
        used = self._firecrawl_credits.used_on(today, CASH)
        if used + CREDITS_PER_SEARCH > DAILY_CASH_CREDITS:
            self._say_allowance_used(queue, records, today)
            return
        brief = dict(briefs)[due.brief_id]
        search = due.search
        try:
            result = self._cash_fares.search(
                search.origin,
                search.destination,
                search.on,
                search.cabin.value.replace(" ", "_"),
                brief.party,
                max_stops=brief.max_stops,
                airlines=brief.airlines,
                avoid_connections=brief.avoid_connections,
            )
        except CashFareError as e:
            logger.warning("Cash search for Brief %s failed: %s", due.brief_id, e.kind)
            self._storage.record_cash_search(
                CashSearchRecord(due.brief_id, search, now, failure=e.kind)
            )
            if e.kind == CashFareError.OUT_OF_CREDITS:
                for brief_id, _ in briefs:
                    if self._storage.add_cash_notice(brief_id, f"out of credits {today}"):
                        self._note(
                            brief_id,
                            "Firecrawl is out of credits, so cash searching has "
                            "stopped for today (UTC). It starts again tomorrow.",
                        )
            return
        self._storage.record_cash_search(CashSearchRecord(due.brief_id, search, now))
        self._storage.save_cash_result(due.brief_id, CashResult(search, now, result))

    def cash_results(self, brief_id: str) -> list[CashResult]:
        """What each good cash search for the Brief returned, oldest first."""
        return self._storage.cash_results(brief_id)

    def cash_day(self, brief_id: str) -> "CashDay":
        """How the Brief's cash searching is going today (UTC), for the job
        summary."""
        today = self._today()
        records = self._cash_records_today()
        mine = [r for r in records if r.brief_id == brief_id]
        used = self._firecrawl_credits.used_on(today, CASH) if self._firecrawl_credits else 0
        waiting = 0
        if used + CREDITS_PER_SEARCH > DAILY_CASH_CREDITS:
            queue = cash_searches.queue(self._running_cash_briefs(), today)
            waiting = sum(
                1 for due in cash_searches.untried(queue, records) if due.brief_id == brief_id
            )
        yesterday = self._cash_tries_on(today - timedelta(days=1)).get(brief_id, [])
        return CashDay(
            tries=len(mine),
            failed=sum(1 for r in mine if r.failure),
            waiting_for_allowance=waiting,
            credits_used=used,
            no_answer_yesterday=bool(yesterday) and all(r.failure for r in yesterday),
        )

    def _cash_tries_on(self, day: date) -> dict[str, list[CashSearchRecord]]:
        """Each Brief's cash search tries on a UTC day, oldest first."""
        since = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
        tries: dict[str, list[CashSearchRecord]] = {}
        for record in self._storage.cash_search_records(since=since):
            if record.at.astimezone(timezone.utc).date() == day:
                tries.setdefault(record.brief_id, []).append(record)
        return tries

    def _say_failed_yesterday(self, briefs, today: date) -> None:
        """Tells each Brief whose every cash search try yesterday failed, once."""
        yesterday = today - timedelta(days=1)
        tries = self._cash_tries_on(yesterday)
        for brief_id, _ in briefs:
            tried = tries.get(brief_id, [])
            if not tried or not all(r.failure for r in tried):
                continue
            if self._storage.add_cash_notice(brief_id, f"no answer {yesterday}"):
                self._note(
                    brief_id,
                    f"No cash search for this Brief got an answer on {yesterday}: "
                    f"{'its only try' if len(tried) == 1 else f'all {len(tried)} tries'} "
                    "failed (Google blocked or limited them, or they timed out). "
                    "The last good results stay as they were.",
                )

    def _say_allowance_used(self, queue, records, today: date) -> None:
        """Tells each Brief with searches still to make today, once a day,
        that they wait for tomorrow."""
        waiting = Counter(
            due.brief_id for due in cash_searches.untried(queue, records)
        )
        for brief_id, count in waiting.items():
            if self._storage.add_cash_notice(brief_id, f"allowance {today}"):
                self._note(
                    brief_id,
                    f"Today's cash allowance of {DAILY_CASH_CREDITS} credits is "
                    f"used up, so {count} of this Brief's searches "
                    f"{'waits' if count == 1 else 'wait'} until tomorrow (UTC).",
                )

    def _note(self, brief_id: str, text: str) -> None:
        """Says something in the Brief's thread. Briefs without a thread
        (added by the admin tool) are told nothing."""
        try:
            thread = self._storage.thread(brief_id)
        except KeyError:
            return
        self._storage.save_thread(brief_id, thread.add(self._message(MessageKind.NOTE, text)))

    def _cash_records_today(self) -> list[CashSearchRecord]:
        today = self._today()
        midnight = datetime(today.year, today.month, today.day, tzinfo=timezone.utc)
        return self._storage.cash_search_records(since=midnight)

    def _running_cash_briefs(self) -> list[tuple[str, CashBrief]]:
        return [(i, b) for i, b in self._running_briefs() if isinstance(b, CashBrief)]

    def _drop_covered(self, brief_id: str, search: AwardSearch) -> None:
        """Forget what earlier searches found when this one covered their
        dates still to come with the same route, cabins and programs: it saw
        the same flights later. The route search starts at today, so without
        this yesterday's would keep seats today's no longer finds."""
        today = self._today()
        for found in self._storage.found_seats(brief_id):
            old = found.search
            same_filters = old != search and search == replace(
                old, first_date=search.first_date, last_date=search.last_date
            )
            if (
                same_filters
                and search.first_date <= max(old.first_date, today)
                and old.last_date <= search.last_date
            ):
                self._storage.drop_found_seats(brief_id, old)

    def pick_searches(self) -> None:
        """Once a day per running Brief, and again that day whenever a new
        version is approved (or its cards reach different programs): ask the
        model for the day's searches within the calls left today, and keep
        the picks code accepts. Skipped at the spend cap; without current
        picks the runner searches each Brief's own route.

        First, the daily check: Briefs past "arrive by" are ended, then the
        busy jobs are turned off when no Brief is running and on when one is
        (see `_check_schedules`). Ending a Brief elsewhere turns nothing off;
        this check does, at 00:05 UTC."""
        self._end_briefs_past_arrive_by()
        self._check_schedules()
        if self.spend_cap_reached():
            return
        today = self._today()
        for brief_id, brief in self._running_award_briefs():
            if self.todays_searches(brief_id) is not None:
                continue
            share = self.call_share(brief_id)
            calls_left = max(share.calls_a_day - share.used_today, 0)
            programs = self._reachable_programs(brief)
            prompt = prompt_for(
                brief,
                day=today,
                calls_left=calls_left,
                programs=programs,
                records=self.search_record(brief_id),
                repeat_every=self._repeat_interval,
            )
            try:
                reply = self._model.respond(prompt)
            except ModelError as e:
                logger.warning("Search picks for Brief %s: %s", brief_id, e)
                # Nothing is kept, so the next run today asks again. Until
                # then the runner searches the Brief's own route.
                continue
            picks = check_picks(
                reply, brief, day=today, calls_left=calls_left, programs=programs
            )
            self._storage.save_search_picks(brief_id, picks)

    def _check_schedules(self) -> None:
        """Turns the busy jobs on if a Brief is running, else off. A Brief
        approved while they go off would find them off, so the running
        Briefs are read again afterwards. A failure is logged; the next
        daily check tries again."""
        if self._schedules is None:
            return
        try:
            running = self.running_brief_ids()
            if running:
                self._schedules.turn_on()
                logger.info("Daily check: %d Brief(s) running; jobs on.", len(running))
                return
            self._schedules.turn_off()
            running = self.running_brief_ids()
            if running:
                self._schedules.turn_on()
                logger.info(
                    "Daily check: no Brief was running, then %d was approved; jobs on.",
                    len(running),
                )
                return
            logger.info("Daily check: no Brief running; jobs off.")
        except SchedulesError as e:
            logger.warning("Daily check: couldn't turn the jobs on or off: %s", e)

    def spend_cap_reached(self) -> bool:
        """Whether this month's spend has reached the cap. A spend that can't
        be read counts as reached, so nothing that costs money runs blind."""
        try:
            return self._spend_meter.spent_this_month_usd() >= self._spend_cap_usd
        except SpendMeterError:
            return True

    def spend_warning(self) -> str | None:
        """What the Planner should know about the spend cap, if anything."""
        try:
            spent = self._spend_meter.spent_this_month_usd()
        except SpendMeterError as e:
            return (
                f"This month's spend couldn't be read ({e}), so search picks "
                "and Proposal building are paused until it can be. Award "
                "searches keep running."
            )
        if spent < self._spend_cap_usd:
            return None
        return (
            f"This month's spend has reached the ${self._spend_cap_usd:,.2f} cap, "
            "so search picks and Proposal building are paused until next "
            "month. Award searches keep running."
        )

    def _reachable_programs(self, brief: Brief) -> frozenset[str]:
        """The Loyalty Programs any of the Brief's Booking Groups can reach."""
        partners = self._storage.transfer_partners()
        if partners is None:
            return frozenset()
        cards = frozenset(
            card for group in brief.booking_groups for card in group.card_programs
        )
        return partners.programs_for(cards)

    def todays_searches(self, brief_id: str) -> SearchPicks | None:
        """The searches picked today for the Brief's running version, or None
        if none were. Picks made for an earlier version, or before its cards
        reached the programs they reach now, don't count."""
        picks = self._storage.search_picks(brief_id)
        brief = self.running_brief(brief_id)
        if (
            picks is None
            or not isinstance(brief, Brief)
            or picks.day != self._today()
            or picks.brief != brief
            or picks.programs != self._reachable_programs(brief)
        ):
            return None
        return picks

    def _next_search(self, brief_id: str, brief: Brief) -> AwardSearch | None:
        """The next search due for the Brief, or None if none is.

        The searches are today's picks or, without picks for today, the
        Brief's own route from today (UTC) or "leave no earlier than",
        whichever is later, to its last day. A search is due unless it got an
        answer (seats or no seats) within the repeat interval; a failed call
        leaves it due. Of those due, the one tried longest ago goes first,
        never-tried first and in pick order among equals, so a search that
        keeps failing doesn't hold up the rest."""
        today = self._today()
        picks = self.todays_searches(brief_id)
        if picks is not None and picks.searches:
            candidates = picks.searches
        else:
            candidates = (_route_search(brief, today),)
        now = self._clock.now()
        answered: set[AwardSearch] = set()
        last_tried: dict[AwardSearch, int] = {}
        midnight = datetime(today.year, today.month, today.day, tzinfo=timezone.utc)
        records = self.search_record(
            brief_id, within=max(self._repeat_interval, now - midnight)
        )
        for position, record in enumerate(records):  # oldest first
            last_tried[record.search] = position
            if record.outcome != Outcome.FAILED and now - record.at < self._repeat_interval:
                answered.add(record.search)
        due = [search for search in candidates if search not in answered]
        if not due:
            return None
        return min(due, key=lambda search: last_tried.get(search, -1))

    def keep_transfer_partners(self, partners: TransferPartnerList) -> None:
        """The Planner's Transfer Partner list, replacing any kept before."""
        self._storage.save_transfer_partners(partners)

    def warnings(self) -> list[str]:
        """What the Planner should fix, such as a stale Transfer Partner list.
        The spend cap has its own `spend_warning`."""
        partners = self._storage.transfer_partners()
        if partners is None:
            return [NO_TRANSFER_PARTNERS]
        warning = partners.staleness_warning(self._today())
        return [warning] if warning else []

    def build_proposals(self) -> None:
        """Rebuild each running Brief's ranked Proposals from its current seats.
        Without a Transfer Partner list no seat is bookable, so none are built.
        Skipped at the spend cap: the last Proposals built stay as they are."""
        if self.spend_cap_reached():
            return
        partners = self._storage.transfer_partners()
        if partners is None:
            return
        for brief_id, brief in self._running_award_briefs():
            seats = self._current_seats(brief_id, brief)
            # Last Seen is left out: seats.aero refreshes it with nothing
            # else changed, and that alone needs no model call or prices.
            inputs = (brief, [replace(seat, last_seen=None) for seat in seats], partners)
            if self._storage.build_inputs(brief_id) == inputs:
                self._refresh_last_seen(brief_id, brief, seats, partners)
                continue
            built = build_proposals(brief, seats, partners, self._today())
            positioning, complete = self._positioning(
                brief_id, brief, built, partners
            )
            built = with_positioning(brief, built, positioning)
            self._storage.save_proposals(brief_id, list(built.proposals))
            if not built.proposals:
                self._ask_past_a_stretch(brief_id, brief, seats, partners)
            if complete:
                # Otherwise the next build tries again: the model call, a
                # price lookup or an award Positioning search fell short.
                self._storage.save_build_inputs(brief_id, inputs)
            short = 0 if complete else self._storage.builds_short(brief_id) + 1
            self._storage.save_builds_short(brief_id, short)

    def _refresh_last_seen(
        self,
        brief_id: str,
        brief: Brief,
        seats: list[AwardSeat],
        partners: TransferPartnerList,
    ) -> None:
        """The kept Proposals with each Booking Group's Last Seen taken from
        the current seats. Building from the seats is plain code: no model
        call and no prices."""
        kept = self._storage.proposals(brief_id)
        built = build_proposals(brief, seats, partners, self._today())
        # Rebuilt Proposals have no Positioning yet, so they are matched
        # without it: each version of a Proposal gets its flight's Last Seen.
        rebuilt = {proposal_id_of(p): p for p in built.proposals}
        refreshed = []
        for proposal in kept:
            match = rebuilt.get(proposal_id_of(replace(proposal, positioning=())))
            if match is None:
                refreshed.append(proposal)
                continue
            seen = {c.booking_group: c.last_seen for c in match.choices}
            choices = tuple(
                replace(c, last_seen=seen.get(c.booking_group, c.last_seen))
                for c in proposal.choices
            )
            refreshed.append(replace(proposal, choices=choices))
        if refreshed != kept:
            self._storage.save_proposals(brief_id, refreshed)

    def _ask_past_a_stretch(
        self,
        brief_id: str,
        brief: Brief,
        seats: list[AwardSeat],
        partners: TransferPartnerList,
    ) -> None:
        """The rule for Stretch questions, kept in code: when a build leaves a
        Brief with no Proposals and some found flight would make one if a
        single cabin's Points Limit bent past its Stretch, ask in the thread
        to go up to the fewest points per seat that would do it. Only one
        question waits at a time, and a cabin the Planner said no to is never
        asked about again at that many points or more. Briefs without a
        thread (added by the admin tool) are never asked."""
        try:
            thread = self._storage.thread(brief_id)
        except KeyError:
            return
        asked = self._storage.stretch_questions(brief_id)
        if any(q.answer is None for q in asked):
            return
        refused: dict[Cabin, int] = {}
        for q in asked:
            if q.answer == StretchAnswer.NO:
                refused[q.cabin] = min(refused.get(q.cabin, q.points_per_seat), q.points_per_seat)
        bend = past_a_stretch(brief, seats, partners, self._today(), refused)
        if bend is None:
            return
        limit = brief.points_limits[bend.cabin]
        self._storage.save_stretch_question(
            brief_id,
            StretchQuestion(
                number=len(asked) + 1,
                cabin=bend.cabin,
                points_per_seat=bend.points_per_seat,
                limit_points=limit.points,
                limit_stretch=limit.stretch,
                flight=bend.proposal.flight_line,
                asked_at=self._clock.now(),
                thread_position=len(thread.messages),
            ),
        )

    def _current_seats(self, brief_id: str, brief: Brief) -> list[AwardSeat]:
        """What each of the Brief's searches last found, together, in a fixed
        order. A flight more than one search found is taken from the latest.

        Only seats leaving between today (UTC) and the Brief's last day, and
        not before "leave no earlier than", count. A search whose whole date
        range falls outside those days is forgotten, so its seats don't
        linger once the flights have left or the Brief's dates move."""
        first = max(self._today(), brief.leave_no_earlier_than)
        last = _last_day(brief)
        seats: dict[tuple, AwardSeat] = {}
        newest_first = sorted(
            self._storage.found_seats(brief_id), key=lambda f: f.at, reverse=True
        )
        for found in newest_first:
            if found.search.last_date < first or found.search.first_date > last:
                self._storage.drop_found_seats(brief_id, found.search)
                continue
            from_this_search: dict[tuple, AwardSeat] = {}
            for seat in found.seats:
                key = _flight_seat(seat)
                if key not in seats and first <= seat.departs_on <= last:
                    from_this_search[key] = seat
            seats |= from_this_search
        return sorted(seats.values(), key=_flight_seat)

    def _positioning(
        self,
        brief_id: str,
        brief: Brief,
        built: BuiltProposals,
        partners: TransferPartnerList,
    ) -> tuple[dict[int, tuple[tuple[PositioningPart, ...], ...]], bool]:
        """Positioning for each Proposal that made the list and needs it, and
        whether it is complete: the model answered, no price lookup failed
        and no award Positioning search was skipped or failed. The model
        chooses what to price, once per build; if the call fails, each end is
        flown on the award flight's day."""
        needing = [
            (i, p) for i, p in enumerate(built.proposals) if needs_positioning(brief, p)
        ]
        if not needing:
            return {}, True
        proposals = [p for _, p in needing]
        model_failed = False
        try:
            picks = choose_positioning(self._model, brief, proposals)
        except ModelError as e:
            logger.warning("Positioning picks for Brief %s: %s", brief_id, e)
            picks = [default_picks(brief, p) for p in proposals]
            model_failed = True
        prices = _FailureNoting(self._positioning_prices, brief_id)
        legs_short: list[_LegShortfall] = []

        def award_flights(origin: str, destination: str, day: date) -> list[AwardSeat]:
            seats = self._award_flights(brief_id, brief, origin, destination, day)
            if isinstance(seats, _LegShortfall):
                legs_short.append(seats)
                return []
            return seats

        pricer = PositioningPricer(
            brief,
            SavedPrices(prices, self._storage, self._clock),
            award_flights,
            partners,
        )
        parts = {
            i: pricer.options(proposal, pick)
            for (i, proposal), pick in zip(needing, picks)
        }
        reasons = _shortfall_reasons(model_failed, prices.failed, legs_short)
        if reasons:
            logger.warning(
                "Positioning for Brief %s is incomplete, so the next build tries "
                "again: %s",
                brief_id,
                "; ".join(reasons),
            )
        return parts, not reasons

    def _award_flights(
        self, brief_id: str, brief: Brief, origin: str, destination: str, day: date
    ) -> "list[AwardSeat] | _LegShortfall":
        """Award seats for a Positioning flight. A lookup saved in the last
        6 hours is reused; otherwise one call is made if the Brief's share of
        today's calls allows, recorded like any other search, and its answer
        saved. A shortfall if it was skipped for the budget or the call
        failed; a failed call is logged."""
        search = _one_day(brief, origin, destination, day)
        key = ("award_flights", origin, destination, day.isoformat(),
               *sorted(cabin.value for cabin in search.cabins))
        now = self._clock.now()
        saved = self._storage.positioning_price(key)
        if saved is not None and now - saved[1] < LEG_LOOKUPS_KEPT:
            return list(saved[0])
        leg_calls_today = sum(1 for r in self._calls_today() if r.for_positioning)
        if leg_calls_today >= self._leg_calls_a_day or not self._calls_left(brief_id):
            return _LegShortfall.SKIPPED
        seats = self._search_and_record(brief_id, search, now, for_positioning=True)
        if seats is None:
            logger.warning(
                "Positioning for Brief %s: leg lookup %s to %s %s failed",
                brief_id, origin, destination, day.isoformat(),
            )
            return _LegShortfall.FAILED
        self._storage.save_positioning_price(key, seats, now)
        return seats

    def _calls_left(self, brief_id: str) -> bool:
        """Whether the Brief's share of today's calls, and the day's total,
        allow one more call."""
        share = self.call_share(brief_id)
        return (
            share.used_today < share.calls_a_day
            and len(self._calls_today()) < DAILY_CALLS
        )

    def _search_and_record(
        self,
        brief_id: str,
        search: AwardSearch,
        at: datetime,
        for_positioning: bool = False,
    ) -> list[AwardSeat] | None:
        """One call to the award source, recorded at `at` with its outcome.
        None if the call failed. A caller that keeps the seats keeps them at
        the same `at`, so the record and the seats match."""
        try:
            seats = self._award_source.search(search)
        except AwardSourceError:
            self._storage.record_search(
                SearchRecord(
                    brief_id, search, at, outcome=Outcome.FAILED,
                    for_positioning=for_positioning,
                )
            )
            return None
        self._storage.record_search(
            SearchRecord(
                brief_id,
                search,
                at,
                outcome=Outcome.SEATS if seats else Outcome.NO_SEATS,
                seats_found=len(seats),
                for_positioning=for_positioning,
            )
        )
        return seats

    def open_proposal(self, brief_id: str, proposal_id: str) -> OpenedProposal:
        """The Planner opened a Proposal: its seats are rechecked with one call
        if the Brief is running and its share of today's calls allows. The
        call is recorded and its seats kept like any search's, so the next
        build uses them. Otherwise, or if the call fails, the Proposal shows
        the seats last seen and says why. A recheck made in the last 10
        minutes is reused instead of spending another call.
        Raises KeyError if the Brief has no such Proposal."""
        listed = {proposal_id_of(p): p for p in self._storage.proposals(brief_id)}
        proposal = listed[proposal_id]
        last_seen = view_of(proposal)
        brief = self.running_brief(brief_id)
        if brief is None:
            paused = self._storage.brief(brief_id).paused
            return OpenedProposal(
                last_seen, False, NOT_RECHECKED_PAUSED if paused else NOT_RECHECKED_ENDED
            )
        search = _one_day(brief, proposal.origin, proposal.destination, proposal.departs_on)
        recent = self._recent_recheck(brief_id, search)
        if recent is not None:
            minutes = int((self._clock.now() - recent.at).total_seconds() // 60)
            fresh = self._fresh(brief, proposal, list(recent.seats), proposal_id)
            when = "just now" if minutes < 1 else f"{minutes} minute{'s' if minutes != 1 else ''} ago"
            if fresh is None:
                return OpenedProposal(last_seen, True, f"Seats rechecked {when}: {GONE}")
            return OpenedProposal(fresh, True, f"Seats rechecked {when}.")
        if not self._calls_left(brief_id):
            share = self.call_share(brief_id)
            return OpenedProposal(
                last_seen,
                False,
                f"Not rechecked: this Brief has used all {share.calls_a_day:,} of "
                "its calls today. These are the seats last seen.",
            )
        at = self._clock.now()
        seats = self._search_and_record(brief_id, search, at)
        if seats is None:
            return OpenedProposal(last_seen, False, RECHECK_FAILED)
        if seats:
            self._storage.save_found_seats(brief_id, FoundSeats(search, at, tuple(seats)))
        else:
            self._storage.drop_found_seats(brief_id, search)
        fresh = self._fresh(brief, proposal, seats, proposal_id)
        if fresh is None:
            return OpenedProposal(last_seen, True, f"Seats rechecked just now: {GONE}")
        return OpenedProposal(
            fresh, True, "Seats rechecked just now, using 1 of this Brief's calls today."
        )

    def _recent_recheck(self, brief_id: str, search: AwardSearch) -> FoundSeats | None:
        """What the same recheck found in the last 10 minutes, if one was made
        and didn't fail. Found nothing counts, with no seats."""
        now = self._clock.now()
        for record in reversed(self.search_record(brief_id, within=RECHECK_REUSE)):
            if now - record.at >= RECHECK_REUSE:
                return None
            if record.search == search and record.outcome != Outcome.FAILED:
                for found in self._storage.found_seats(brief_id):
                    if found.search == search and found.at == record.at:
                        return found
                return FoundSeats(search, record.at, ())
        return None

    def _fresh(
        self, brief: Brief, proposal: Proposal, seats: list[AwardSeat], proposal_id: str
    ) -> ProposalView | None:
        """The Proposal rebuilt from rechecked seats, keeping its Positioning,
        or None if the flight no longer fits every Booking Group."""
        partners = self._storage.transfer_partners()
        if partners is None:
            return None
        built = build_proposals(brief, seats, partners, self._today())
        for rebuilt in built.proposals:
            # Positioning, and how it is paid, is part of the ID.
            rebuilt = replace(rebuilt, positioning=proposal.positioning)
            if proposal_id_of(rebuilt) == proposal_id:
                again = with_positioning(brief, BuiltProposals((rebuilt,)), {})
                return view_of(again.proposals[0])
        return None

    def send_alerts(self) -> dict[str, int]:
        """Email the Planner about each running Brief's Proposals that are new
        or worth a repeat (for a Cash Brief, see `decide_cash_alerts`), and
        send its weekly summary when one is due. Ended Briefs get neither. Returns how many emails each running Brief got."""
        sent = {}
        for brief_id, brief in self._running_award_briefs():
            # A build that fell short can keep or drop Proposals the next one
            # won't, so flight alerts wait for one that finishes, though not
            # past a few in a row, so a long outage can't hide new seats.
            short = self._storage.builds_short(brief_id)
            decision = decide_alerts(
                brief,
                self._storage.proposals(brief_id),
                self._storage.alert_history(brief_id),
                now=self._clock.now(),
                to=self._planner_email,
                thread_link=self.thread_link(brief_id),
                hold_flight_alerts=0 < short < BUILDS_SHORT_BEFORE_ALERTING,
            )
            for email in decision.emails:
                self._mailer.send(email)
            if decision.changes:
                self._say_what_changed(brief_id, decision.changes)
            # Saved only once sent, so a failed send is decided again next time.
            history = decision.history
            self._storage.save_alert_history(brief_id, history)
            sent[brief_id] = len(decision.emails)
            for question in self._storage.stretch_questions(brief_id):
                if question.answer is not None or question.number in history.questions_emailed:
                    continue
                self._mailer.send(self._question_email(brief, brief_id, question))
                history = replace(
                    history,
                    questions_emailed=history.questions_emailed | {question.number},
                )
                self._storage.save_alert_history(brief_id, history)
                sent[brief_id] += 1
        for brief_id, brief in self._running_cash_briefs():
            decision = decide_cash_alerts(
                brief,
                self._cash_proposals(brief_id, brief),
                self._storage.alert_history(brief_id),
                now=self._clock.now(),
                to=self._planner_email,
                thread_link=self.thread_link(brief_id),
            )
            for email in decision.emails:
                self._mailer.send(email)
            if decision.changes:
                self._say_in_thread(brief_id, f"Alert sent: {_and(decision.changes)}.")
            # Saved only once sent, so a failed send is decided again next time.
            self._storage.save_alert_history(brief_id, decision.history)
            sent[brief_id] = len(decision.emails)
        return sent

    def _say_what_changed(self, brief_id: str, changes: tuple[str, ...]) -> None:
        """The alert email's news, in the thread too, so the Planner can open
        the Proposals tab from the chat. Briefs without a thread (added by the
        admin tool) get only the email."""
        self._say_in_thread(brief_id, _what_changed(changes))

    def _say_in_thread(self, brief_id: str, text: str) -> None:
        """News of the Brief's Proposals in its thread. Briefs without a
        thread (added by the admin tool) get none."""
        try:
            thread = self._storage.thread(brief_id)
        except KeyError:
            return
        self._storage.save_thread(
            brief_id, thread.add(self._message(MessageKind.PROPOSALS, text))
        )

    def _question_email(
        self, brief: Brief, brief_id: str, question: StretchQuestion
    ) -> Email:
        return Email(
            to=self._planner_email,
            subject=f"Travel Scout question: {brief.origin} to {brief.destination}",
            body=(
                f"{question.text}\n\n"
                f"Answer it in the thread: {self.thread_link(brief_id)}"
                f"#stretch-{question.number}\n"
            ),
        )

    def send_test_email(self) -> None:
        """One email to the Planner, to check that mail gets through."""
        self._mailer.send(
            Email(
                to=self._planner_email,
                subject="Travel Scout test email",
                body=(
                    "This is a test from Travel Scout. If it arrived, alerts and "
                    "weekly summaries will too.\n\n"
                    f"Travel Scout: {self._app_url or '(no app URL set yet)'}\n"
                ),
            )
        )

    def thread_link(self, brief_id: str) -> str:
        """The link an email gives for the Brief's thread: Travel Tabby's
        Scout tab open on this Brief (ADR 0005, #84)."""
        return f"{self._app_url}/?{urlencode({'scout': brief_id})}"

    def _end_briefs_past_arrive_by(self) -> None:
        """Running and paused Briefs alike end once their last day passes."""
        for brief_id in self._storage.brief_ids():
            history = self._storage.brief(brief_id)
            if history.approved_version is None or history.ended_because is not None:
                continue
            brief = history.versions[history.approved_version - 1]
            if self._today() > _last_day(brief):
                self._end(brief_id, EndReason.ARRIVE_BY_PASSED)

    def _today(self) -> date:
        return self._clock.now().astimezone(timezone.utc).date()

    def _calls_today(self) -> list[SearchRecord]:
        """Today's calls, by the UTC date of the clock."""
        today = self._today()
        midnight = datetime(today.year, today.month, today.day, tzinfo=timezone.utc)
        return [
            record
            for record in self._storage.search_records(since=midnight)
            if record.at.astimezone(timezone.utc).date() == today
        ]

    def running_brief(self, brief_id: str) -> AnyBrief | None:
        """The version of the Brief that runs, or None if none is approved
        or the Brief has ended."""
        return self._storage.brief(brief_id).runnable()

    def running_brief_ids(self) -> list[str]:
        """The IDs of Briefs with an approved version that haven't ended."""
        return [brief_id for brief_id, _ in self._running_briefs()]

    def running_award_brief_ids(self) -> list[str]:
        """The IDs of running award Briefs: the ones the award jobs work on."""
        return [brief_id for brief_id, _ in self._running_award_briefs()]

    def running_cash_brief_ids(self) -> list[str]:
        """The IDs of running Cash Briefs: the ones cash searches are made for."""
        return [brief_id for brief_id, _ in self._running_cash_briefs()]

    def _running_award_briefs(self) -> list[tuple[str, Brief]]:
        return [(i, b) for i, b in self._running_briefs() if isinstance(b, Brief)]

    def _running_briefs(self) -> list[tuple[str, AnyBrief]]:
        """Each Brief of either kind with an approved version, paired with its
        ID."""
        running = []
        for brief_id in self._storage.brief_ids():
            brief = self._storage.brief(brief_id).runnable()
            if brief is not None:
                running.append((brief_id, brief))
        return running

    # --- The chat thread ----------------------------------------------------

    def start_thread(self, *, owner_id: str, prompt: str) -> str:
        """The Planner's first message opens a thread. Returns the thread's ID,
        which becomes its Brief's ID. Nothing runs until a version is approved."""
        thread_id = self._storage.add_thread(Thread(owner_id=owner_id, messages=()))
        self.say(thread_id, prompt)
        return thread_id

    def say(self, thread_id: str, text: str) -> None:
        """A message from the Planner. Until the thread's kind of Brief is
        known, the model reads which kind it is (award or cash) along with
        the values, from everything the Planner has written, and code asks
        when it can't tell. Then the model reads each message into values;
        code asks for whatever required value is still missing, or shows the
        Brief card once nothing is. A changed Brief is a new version to
        approve."""
        thread = self._storage.thread(thread_id).add(self._message(MessageKind.PLANNER, text))
        ended = self._ended(thread_id, thread)
        if ended is not None:
            note = f"This Brief has ended ({ended.value}). Start a new thread for a new Brief."
            self._storage.save_thread(thread_id, thread.add(self._message(MessageKind.NOTE, note)))
            return
        paused = self._chat_paused()
        if paused is not None:
            self._storage.save_thread(thread_id, thread.add(self._message(MessageKind.NOTE, paused)))
            return
        kind = thread.brief_kind
        last = thread.last_question
        asked = last.text if last else None
        if kind is None:
            prompt = kind_and_values_prompt(thread.planner_words, self._today())
        elif kind == BriefKind.CASH:
            prompt = cash_extraction_prompt(thread.cash, asked, text, self._today())
        else:
            prompt = extraction_prompt(thread.draft, asked, text, self._today())
        try:
            reply = self._model.respond(prompt)
            values, vague = read_extraction(reply)
        except ModelError as e:
            logger.warning("Reading a message in thread %s: %s", thread_id, e)
            note = (
                "Travel Scout couldn't reach the model just now, so that message "
                "wasn't read. Please send it again."
            )
            self._storage.save_thread(thread_id, thread.add(self._message(MessageKind.NOTE, note)))
            return
        except UnreadableReply as e:
            logger.warning("Reading a message in thread %s: %s", thread_id, e)
            note = "Travel Scout couldn't read that just now. Please send it again."
            self._storage.save_thread(thread_id, thread.add(self._message(MessageKind.NOTE, note)))
            return
        words = text
        if kind is None:
            kind = read_kind(reply)
            if kind is None:
                question = self._message(
                    MessageKind.QUESTION, KIND_QUESTION, asks=(Ask("kind"),)
                )
                self._storage.save_thread(thread_id, thread.add(question))
                return
            # The values were read from every message so far, so check their
            # quotes against all of them.
            thread, words = replace(thread, kind=kind), thread.planner_words
        if kind == BriefKind.CASH:
            thread = self._read_cash(thread_id, thread, values, vague, words, text)
        else:
            thread = self._read_award(thread_id, thread, values, vague, words, text)
        self._storage.save_thread(thread_id, thread)

    def _read_award(self, thread_id, thread, values, vague, words, text) -> Thread:
        refused: list[str] = []
        draft = apply_extraction(thread.draft, values, words, vague, notes=refused)
        notes = reach_notes(thread.draft, draft) + refused
        changed = draft != thread.draft
        thread = replace(thread, draft=draft).add(
            *(self._message(MessageKind.NOTE, note) for note in notes)
        )
        return self._ask_or_show_card(
            thread_id,
            thread,
            asks=with_vague_words(missing(draft), vague),
            changed=changed,
            text=text,
            make_brief=lambda: brief_from(draft, thread.owner_id),
            rows=card_rows,
            wording=question_text,
            search="an award flight search",
        )

    def _read_cash(self, thread_id, thread, values, vague, words, text) -> Thread:
        notes: list[str] = []
        draft = cash_chat.apply_extraction(
            thread.cash, values, words, vague, find_places=self._find_places, notes=notes
        )
        changed = draft != thread.cash
        thread = replace(thread, cash=draft).add(
            *(self._message(MessageKind.NOTE, note) for note in notes)
        )
        return self._ask_or_show_card(
            thread_id,
            thread,
            asks=with_vague_words(cash_chat.asks(draft, vague), vague),
            changed=changed,
            text=text,
            make_brief=lambda: cash_chat.brief_from(draft, thread.owner_id),
            rows=lambda brief: cash_chat.card_rows(brief, self._today()),
            wording=cash_chat.question_text,
            search="a cash fare search on Google Flights",
        )

    def _ask_or_show_card(
        self, thread_id, thread, *, asks, changed, text, make_brief, rows, wording, search
    ) -> Thread:
        """Asks for what is missing, or shows the Brief card as a new version
        if anything changed."""
        if asks:
            phrased = self._phrase(asks, text, wording, search)
            return thread.add(self._message(MessageKind.QUESTION, phrased, asks=tuple(asks)))
        if not changed and thread.card_version is not None:
            return thread.add(
                self._message(
                    MessageKind.NOTE,
                    "Nothing in the Brief changed. Its latest card is above.",
                )
            )
        brief = make_brief()
        version = self._store_version(thread_id, thread, brief)
        return replace(thread, card_version=version).add(
            self._message(
                MessageKind.BRIEF_CARD,
                f"Here is the Brief, version {version}. "
                "Nothing runs until you tap Approve.",
                card=BriefCard(version, rows(brief)),
            )
        )

    def _find_places(self, query: str):
        if self._places is None:
            raise PlaceLookupError("no place lookup is configured")
        return self._places.suggest(query)

    def approve_thread(self, thread_id: str, version: int) -> None:
        """The Planner tapped Approve on a Brief card. Only the latest card can
        be approved; the Brief's own validation decides whether it runs."""
        thread = self._storage.thread(thread_id)
        if self._ended(thread_id, thread) is not None:
            reply = self._message(MessageKind.NOTE, "This Brief has ended.")
        elif version != thread.card_version:
            reply = self._message(
                MessageKind.NOTE,
                f"Version {version} isn't the latest card. Approve the latest one.",
            )
        else:
            was_paused = self._storage.brief(thread_id).paused
            try:
                jobs_on = self.approve(thread_id, version)
            except InvalidBrief as refused:
                reply = self._message(
                    MessageKind.NOT_APPROVED,
                    f"Version {version} can't be approved yet. Tell me what to change.",
                    version=version,
                    reasons=tuple(refused.reasons),
                )
            else:
                done = "approved and resumed" if was_paused else "approved"
                said = f"Version {version} {done}. {self._what_runs(thread_id, jobs_on)}"
                reply = self._message(MessageKind.APPROVED, said, version=version)
        self._storage.save_thread(thread_id, thread.add(reply))

    def thread(self, thread_id: str) -> ThreadView:
        """The thread as the Planner sees it, with the Brief's share of the
        daily call budget. Raises KeyError if there is no such thread."""
        thread = self._storage.thread(thread_id)
        history = self._history(thread_id, thread)
        approved = history.approved_version if history else None
        ended = history.ended_because if history else None
        if ended is not None:
            status = ThreadStatus.ENDED
        elif history is not None and history.paused:
            status = ThreadStatus.PAUSED
        elif approved is not None:
            status = ThreadStatus.RUNNING
        elif thread.card_version is not None:
            status = ThreadStatus.WAITING_FOR_APPROVAL
        else:
            status = ThreadStatus.DRAFTING
        share = self.call_share(thread_id)
        proposals = self._storage.proposals(thread_id)
        now = self._clock.now()
        approved_brief = history.versions[approved - 1] if approved is not None else None
        brief = approved_brief if isinstance(approved_brief, Brief) else None
        cash = (
            self._cash_proposals(thread_id, approved_brief)
            if isinstance(approved_brief, CashBrief)
            else None
        )
        return ThreadView(
            thread_id=thread_id,
            owner_id=thread.owner_id,
            title=title_of(thread),
            status=status,
            messages=self._with_questions(thread_id, thread),
            approved_version=approved,
            pending_version=(
                thread.card_version
                if ended is None and thread.card_version != approved
                else None
            ),
            calls_a_day=share.calls_a_day,
            calls_used_today=share.used_today,
            ended_because=ended.value if ended else None,
            last_build_short=(
                brief is not None and self._storage.builds_short(thread_id) > 0
            ),
            proposals=tuple(view_of(p) for p in proposals),
            days=(
                group_by_day(proposals, self._storage.alert_history(thread_id), now, brief)
                if brief is not None
                else ()
            ),
            picks=picks_view(proposals, brief, now) if brief is not None else NO_PICKS_VIEW,
            cash_days=cash.days if cash else (),
            cash_pick=cash.cheapest if cash else None,
        )

    def _cash_proposals(self, brief_id: str, brief: CashBrief) -> CashProposals:
        """The Cash Brief's Proposals from its kept results, each marked
        "as of" its day when a newer try of its search failed."""
        results = self._storage.cash_results(brief_id)
        records = []
        if results:
            since = min(r.seen_at for r in results)
            records = [
                r
                for r in self._storage.cash_search_records(since=since)
                if r.brief_id == brief_id
            ]
        return cash_proposals(brief, results, records, self._today())

    def booked_thread(self, thread_id: str) -> None:
        """The Planner tapped Booked in the thread."""
        self._end_thread(thread_id, EndReason.BOOKED, "Booked.")

    def _what_runs(self, brief_id: str, jobs_on: bool) -> str:
        """What the Brief's searches use, now that it runs."""
        brief = self.running_brief(brief_id)
        if isinstance(brief, CashBrief):
            return (
                f"Its cash searches use {credits_a_day(brief, self._today())} of "
                f"the {DAILY_CASH_CREDITS} credits a day Cash Briefs share."
            )
        start = (
            "Searches start on the next run"
            if jobs_on
            else "Searches start after the next daily check at 00:05 UTC"
        )
        share = self.call_share(brief_id)
        return f"{start}, within this Brief's share of {share.calls_a_day} calls a day."

    def resume_thread(self, thread_id: str) -> None:
        """The Planner tapped Resume in the thread."""
        thread = self._storage.thread(thread_id)
        why_not = self._cant_switch(thread_id, thread, pausing=False)
        if why_not is not None:
            self._storage.save_thread(
                thread_id, thread.add(self._message(MessageKind.NOTE, why_not))
            )
            return
        try:
            jobs_on = self.resume(thread_id)
        except InvalidBrief as refused:
            reply = self._message(
                MessageKind.NOT_RESUMED,
                "This Brief can't resume.",
                reasons=tuple(refused.reasons),
            )
        else:
            reply = self._message(
                MessageKind.RESUMED, f"Resumed. {self._what_runs(thread_id, jobs_on)}"
            )
        self._storage.save_thread(thread_id, thread.add(reply))

    def _cant_switch(self, thread_id: str, thread: Thread, *, pausing: bool) -> str | None:
        """Why the Brief can't be paused (or resumed), if it can't."""
        history = self._history(thread_id, thread)
        if history is None or history.approved_version is None:
            verb = "pause" if pausing else "resume"
            return f"There's no Brief to {verb} yet. Nothing runs until a Brief is approved."
        if history.ended_because is not None:
            return f"This Brief has ended ({history.ended_because.value})."
        if pausing and history.paused:
            return "This Brief is already paused."
        if not pausing and not history.paused:
            return "This Brief isn't paused."
        return None

    def pause_thread(self, thread_id: str) -> None:
        """The Planner tapped Pause in the thread."""
        thread = self._storage.thread(thread_id)
        why_not = self._cant_switch(thread_id, thread, pausing=True)
        if why_not is not None:
            reply = self._message(MessageKind.NOTE, why_not)
        else:
            self.pause(thread_id)
            reply = self._message(
                MessageKind.PAUSED,
                "Paused. This Brief won't search, build Proposals or send alerts "
                "until you resume it. You can still change it here.",
            )
        self._storage.save_thread(thread_id, thread.add(reply))

    def _end_thread(self, thread_id: str, reason: EndReason, said: str) -> None:
        thread = self._storage.thread(thread_id)
        if thread.card_version is None:
            reply = self._message(
                MessageKind.NOTE,
                "There's no Brief to end yet. Nothing runs until a Brief is approved.",
            )
        elif (ended := self._ended(thread_id, thread)) is not None:
            reply = self._message(
                MessageKind.NOTE, f"This Brief has already ended ({ended.value})."
            )
        else:
            self._end(thread_id, reason)
            reply = self._message(
                MessageKind.ENDED,
                f"{said} This Brief has ended: no more searches, Proposals or alerts.",
            )
        self._storage.save_thread(thread_id, thread.add(reply))

    def _with_questions(self, thread_id: str, thread: Thread) -> tuple[Message, ...]:
        """The thread's messages with its Stretch questions placed where they
        were asked."""
        messages = list(thread.messages)
        for question in reversed(self._storage.stretch_questions(thread_id)):
            messages.insert(
                question.thread_position,
                Message(
                    kind=MessageKind.STRETCH_QUESTION,
                    text=question.text,
                    at=question.asked_at,
                    stretch=question,
                ),
            )
        return tuple(messages)

    def answer_stretch(self, thread_id: str, number: int, *, yes: bool) -> None:
        """The Planner answered a Stretch question. The answer is recorded on
        the question and in the thread. Yes is the Planner's approval of that
        one change: a new version of the running Brief, with the cabin's
        Stretch raised to cover the points asked about, runs at once. While
        a newer card waits for approval, Yes is refused with a note and the
        question stays open, so that card isn't dropped. No changes nothing.
        Raises KeyError if there is no such question."""
        thread = self._storage.thread(thread_id)
        [question] = [
            q for q in self._storage.stretch_questions(thread_id) if q.number == number
        ] or [None]
        if question is None:
            raise KeyError(number)
        cabin, points = question.cabin.value, question.points_per_seat
        if question.answer is not None:
            note = f"That question was already answered ({question.answer.value})."
            self._storage.save_thread(thread_id, thread.add(self._message(MessageKind.NOTE, note)))
            return
        history = self._storage.brief(thread_id)
        running = history.runnable()
        if history.paused:
            # Yes would approve a new version and quietly resume the Brief.
            note = "This Brief is paused. Resume it, then answer this question."
            self._storage.save_thread(thread_id, thread.add(self._message(MessageKind.NOTE, note)))
            return
        if running is None:
            note = "This Brief has ended, so the question no longer needs an answer."
            self._storage.save_thread(thread_id, thread.add(self._message(MessageKind.NOTE, note)))
            return
        pending = thread.card_version
        if yes and pending is not None and pending != history.approved_version:
            # A Yes approves a new version made from the running one, which
            # would leave the newer card behind unapproved and unseen.
            note = (
                f"Version {pending} is waiting for your approval, so I can't add "
                f"the Stretch yet. Approve version {pending} or tell me what to "
                "change, then answer this question again."
            )
            self._storage.save_thread(thread_id, thread.add(self._message(MessageKind.NOTE, note)))
            return
        answer = StretchAnswer.YES if yes else StretchAnswer.NO
        self._storage.save_stretch_question(
            thread_id, replace(question, answer=answer, answered_at=self._clock.now())
        )
        if not yes:
            thread = thread.add(
                self._message(
                    MessageKind.PLANNER,
                    f"No, keep {cabin} within {question.limit_points + question.limit_stretch:,} points per seat.",
                ),
                self._message(
                    MessageKind.NOTE,
                    "Noted. I'll keep searching within the current limits and won't "
                    f"ask about {cabin} at {points:,} points or more again.",
                ),
            )
            self._storage.save_thread(thread_id, thread)
            return
        limit = running.points_limits[question.cabin]
        stretch = max(limit.stretch, points - limit.points)
        changed = replace(
            running,
            points_limits={
                **running.points_limits,
                question.cabin: PointsLimit(limit.points, stretch=stretch),
            },
        )
        version = history.revise(changed)
        history.approve(version)
        self._storage.save_brief(thread_id, history)
        draft = replace(
            thread.draft,
            points_stretches={**thread.draft.points_stretches, question.cabin: stretch},
        )
        thread = replace(thread, draft=draft, card_version=version).add(
            self._message(
                MessageKind.PLANNER, f"Yes, go up to {points:,} points per seat in {cabin}."
            ),
            self._message(
                MessageKind.APPROVED,
                f"Version {version} approved: {cabin} may now go up to "
                f"{limit.points + stretch:,} points per seat (Points Limit "
                f"{limit.points:,}, Stretch {stretch:,}). Proposals past the "
                "Points Limit are labeled stretched.",
                version=version,
            ),
        )
        self._storage.save_thread(thread_id, thread)

    def threads(self, owner_id: str) -> list[ThreadView]:
        """The Planner's threads, newest first."""
        views = [self.thread(thread_id) for thread_id in self._storage.thread_ids()]
        return [view for view in reversed(views) if view.owner_id == owner_id]

    def _chat_paused(self) -> str | None:
        """Why the model can't read the Planner's messages now, if it can't:
        at the spend cap, or when the spend can't be read. Only reading
        messages needs the model; the buttons never do."""
        still = (
            "Approve, Booked, Pause, Resume and Stretch answers still work, and award "
            "searches keep running."
        )
        try:
            spent = self._spend_meter.spent_this_month_usd()
        except SpendMeterError:
            return (
                "This month's spend couldn't be read, so I can't read new "
                f"messages until it can. {still}"
            )
        if spent < self._spend_cap_usd:
            return None
        return (
            f"This month's spend has reached the ${self._spend_cap_usd:,.2f} cap, "
            f"so I can't read new messages until next month. {still}"
        )

    def _phrase(
        self, asks, text: str, wording=question_text, search="an award flight search"
    ) -> str:
        """The model words the questions code chose; code's own wording if
        the call fails."""
        try:
            phrased = self._model.respond(question_prompt(asks, text, wording, search)).strip()
        except ModelError as e:
            logger.warning("Wording a question: %s", e)
            phrased = ""
        return phrased or default_question(asks, wording)

    def _store_version(self, thread_id: str, thread: Thread, brief: Brief) -> int:
        """The Brief's version number, adding it as a new version if it differs
        from the latest. A new version doesn't run until approved."""
        if thread.card_version is None:
            self._storage.save_brief(thread_id, BriefHistory(brief))
            return 1
        history = self._storage.brief(thread_id)
        if history.versions[-1] == brief:
            return len(history.versions)
        version = history.revise(brief)
        self._storage.save_brief(thread_id, history)
        return version

    def _history(self, thread_id: str, thread: Thread) -> BriefHistory | None:
        if thread.card_version is None:
            return None
        return self._storage.brief(thread_id)

    def _ended(self, thread_id: str, thread: Thread) -> EndReason | None:
        history = self._history(thread_id, thread)
        return history.ended_because if history else None

    def _message(self, kind: MessageKind, text: str, **extra) -> Message:
        return Message(kind=kind, text=text, at=self._clock.now(), **extra)

    def proposals(self, brief_id: str) -> list[Proposal]:
        """The Brief's current Proposals, as last built."""
        return self._storage.proposals(brief_id)


_CHANGE_WORDS = {
    # what the alert email says -> (one, more than one)
    "New": ("new Proposal", "new Proposals"),
    "price dropped": ("price drop", "price drops"),
    "back in availability": ("back in availability", "back in availability"),
    "seats running low": ("running low on seats", "running low on seats"),
}


def _what_changed(changes: tuple[str, ...]) -> str:
    """E.g. "3 new Proposals and 1 price drop.": new first, then drops,
    flights back and flights low on seats."""
    parts = []
    known = [c for c in _CHANGE_WORDS if c in changes]
    for change in known + [c for c in dict.fromkeys(changes) if c not in _CHANGE_WORDS]:
        n = changes.count(change)
        one, more = _CHANGE_WORDS.get(change, (change, change))
        parts.append(f"{n} {one if n == 1 else more}")
    return _and(parts) + "."


def _and(parts) -> str:
    """E.g. "a, b and c"."""
    parts = list(parts)
    if len(parts) > 1:
        parts[-2:] = [f"{parts[-2]} and {parts[-1]}"]
    return ", ".join(parts)


class _LegShortfall(Enum):
    """Why a connecting leg's award lookup gave no answer."""

    SKIPPED = "skipped for the call budget"
    FAILED = "failed"


def _shortfall_reasons(
    model_failed: bool, prices_failed: int, legs_short: list[_LegShortfall]
) -> list[str]:
    """What kept a build's Positioning from being complete, in words."""
    reasons = ["model call failed"] if model_failed else []
    if prices_failed:
        reasons.append(f"{_count(prices_failed, 'price lookup')} failed")
    for shortfall in _LegShortfall:
        n = legs_short.count(shortfall)
        if n:
            reasons.append(f"{_count(n, 'leg lookup')} {shortfall.value}")
    return reasons


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


class _FailureNoting:
    """Positioning prices for one build that count and log each lookup that
    failed, with what it looked up and why. A lookup that failed isn't tried
    again in the same build, which would only add to a rate limit; the next
    build tries it again. Messages never hold the API key."""

    def __init__(self, prices: PositioningPrices, brief_id: str) -> None:
        self._prices = prices
        self._brief_id = brief_id
        self._failures: dict[str, PositioningPriceError] = {}

    @property
    def failed(self) -> int:
        return len(self._failures)

    def _call(self, what: str, look_up, *args):
        if what in self._failures:
            raise self._failures[what]
        try:
            return look_up(*args)
        except PositioningPriceError as e:
            self._failures[what] = e
            logger.warning(
                "Positioning for Brief %s: price lookup %s failed (%s)",
                self._brief_id, what, e,
            )
            raise

    def flight_fares(self, origin, destination, on, travelers):
        what = f"flight_fares {origin} to {destination} {on.isoformat()}"
        return self._call(
            what, self._prices.flight_fares, origin, destination, on, travelers
        )

    def stay(self, airport, check_in, nights, travelers):
        what = f"stay {airport} {check_in.isoformat()} for {_count(nights, 'night')}"
        return self._call(what, self._prices.stay, airport, check_in, nights, travelers)

    def train_estimate(self, origin, destination):
        what = f"train_estimate {origin} to {destination}"
        return self._call(what, self._prices.train_estimate, origin, destination)


def _last_day(brief: Brief) -> date:
    """The last UTC day the Brief runs: "arrive by" plus any Stretch on it."""
    return brief.arrive_by + timedelta(days=brief.arrive_by_stretch_days)


def _route_search(brief: Brief, today: date) -> AwardSearch:
    """The Brief's own route, from today or "leave no earlier than",
    whichever is later, to its last day, in every cabin some Booking Group
    accepts."""
    return AwardSearch(
        origins=brief.origin,
        destinations=brief.destination,
        first_date=max(today, brief.leave_no_earlier_than),
        last_date=_last_day(brief),
        cabins=frozenset(
            cabin for group in brief.booking_groups for cabin in group.acceptable_cabins
        ),
    )


def _one_day(brief: Brief, origin: str, destination: str, day: date) -> AwardSearch:
    """One route on one day, in every cabin some Booking Group accepts."""
    return AwardSearch(
        origins=origin,
        destinations=destination,
        first_date=day,
        last_date=day,
        cabins=frozenset(
            cabin for group in brief.booking_groups for cabin in group.acceptable_cabins
        ),
    )


def _flight_seat(seat: AwardSeat) -> tuple:
    """Which flight, cabin and program a seat is, whatever search found it."""
    return (
        seat.departs_on,
        seat.origin,
        seat.destination,
        seat.departs_at or "",
        seat.flight_numbers or "",
        seat.cabin.value,
        seat.program,
    )
