"""The Engine: the one module the scheduled jobs and the chat API call.

It holds no state of its own between calls; everything lives in Storage.
"""

from dataclasses import dataclass, replace
from datetime import date, timedelta, timezone
from decimal import Decimal

from travel_scout.alerts import decide_alerts
from travel_scout.brief import Brief, BriefHistory, EndReason, InvalidBrief
from travel_scout.chat import (
    BriefCard,
    Message,
    MessageKind,
    Thread,
    ThreadStatus,
    ThreadView,
    UnreadableReply,
    apply_extraction,
    brief_from,
    card_rows,
    default_question,
    extraction_prompt,
    missing,
    question_prompt,
    read_extraction,
    title_of,
    with_vague_words,
)
from travel_scout.ports import (
    AwardSearch,
    AwardSeat,
    AwardSource,
    AwardSourceError,
    Clock,
    Email,
    FoundSeats,
    Mailer,
    Model,
    ModelError,
    Outcome,
    PositioningPrices,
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
from travel_scout.proposal import PositioningPart, Proposal
from travel_scout.proposal_builder import (
    BuiltProposals,
    build_proposals,
    needs_positioning,
    with_positioning,
)
from travel_scout.search_picks import check_picks, prompt_for
from travel_scout.transfer_partners import TransferPartnerList

NO_TRANSFER_PARTNERS = (
    "There is no Transfer Partner list yet, so no Proposals can be built."
)

DAILY_CALLS = 600
"""seats.aero calls a day for all Briefs together. The day resets at midnight UTC."""

MONTHLY_SPEND_CAP_USD = Decimal(25)
"""Bedrock, AWS and Firecrawl together, per calendar month. At the cap the
Engine stops search picks and Proposal building; searches keep running."""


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
    ) -> None:
        """`planner_email` is where alerts and summaries go. `app_url` is the
        chat's base URL; a Brief's thread is at `{app_url}/briefs/{brief_id}`.
        `spend_cap_usd` is the monthly spend cap (see `spend_cap_reached`)."""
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

    def draft(self, brief: Brief) -> str:
        """Store a new Brief as version 1, not yet approved. Returns its ID."""
        return self._storage.add_brief(BriefHistory(brief))

    def approve(self, brief_id: str, version: int) -> None:
        """Approve a Brief version so it runs. Raises InvalidBrief if it can't."""
        history = self._storage.brief(brief_id)
        history.approve(version)
        self._storage.save_brief(brief_id, history)

    def booked(self, brief_id: str) -> None:
        """The Planner tapped Booked: the Brief ends and stops searching."""
        self._end(brief_id, EndReason.BOOKED)

    def stop(self, brief_id: str) -> None:
        """The Planner tapped Stop: the Brief ends and stops searching."""
        self._end(brief_id, EndReason.STOPPED)

    def ended_because(self, brief_id: str) -> EndReason | None:
        """Why the Brief ended, or None while it hasn't."""
        return self._storage.brief(brief_id).ended_because

    def _end(self, brief_id: str, reason: EndReason) -> None:
        history = self._storage.brief(brief_id)
        history.end(reason)
        self._storage.save_brief(brief_id, history)

    def call_share(self, brief_id: str) -> CallShare:
        """The Brief's even share of today's calls, and how many it has used."""
        running = [running_id for running_id, _ in self._running_briefs()]
        calls_a_day = DAILY_CALLS // len(running) if brief_id in running else 0
        used_today = sum(
            1 for record in self._calls_today() if record.brief_id == brief_id
        )
        return CallShare(calls_a_day, used_today)

    def search_record(self, brief_id: str) -> list[SearchRecord]:
        """Every search made for the Brief and its outcome, oldest first."""
        return [
            record
            for record in self._storage.search_records()
            if record.brief_id == brief_id
        ]

    def run_due_searches(self) -> None:
        self._end_briefs_past_arrive_by()
        for brief_id, brief in self._running_briefs():
            if len(self._calls_today()) >= DAILY_CALLS:
                return
            share = self.call_share(brief_id)
            if share.used_today >= share.calls_a_day:
                continue
            search = self._next_search(brief_id, brief, share.used_today)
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

    def pick_searches(self) -> None:
        """Once a day per running Brief: ask the model for the day's searches
        and keep the picks code accepts. Skipped at the spend cap; without
        picks the runner searches each Brief's own route."""
        if self.spend_cap_reached():
            return
        today = self._today()
        for brief_id, brief in self._running_briefs():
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
            )
            try:
                reply = self._model.respond(prompt)
            except ModelError:
                # Nothing is kept, so the next run today asks again. Until
                # then the runner searches the Brief's own route.
                continue
            picks = check_picks(
                reply, brief, day=today, calls_left=calls_left, programs=programs
            )
            self._storage.save_search_picks(brief_id, picks)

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
        """The searches picked for the Brief today, or None if none were."""
        picks = self._storage.search_picks(brief_id)
        if picks is None or picks.day != self._today():
            return None
        return picks

    def _next_search(self, brief_id: str, brief: Brief, used_today: int) -> AwardSearch:
        """The next of today's picked searches, in turn. Without picks for
        today, the Brief's own route over its dates."""
        picks = self.todays_searches(brief_id)
        if picks is not None and picks.searches:
            return picks.searches[used_today % len(picks.searches)]
        return AwardSearch(
            origin=brief.origin,
            destination=brief.destination,
            first_date=brief.leave_no_earlier_than,
            last_date=brief.arrive_by,
            cabins=frozenset(
                cabin
                for group in brief.booking_groups
                for cabin in group.acceptable_cabins
            ),
        )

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
        for brief_id, brief in self._running_briefs():
            seats = self._current_seats(brief_id, brief)
            inputs = (brief, seats, partners)
            if self._storage.build_inputs(brief_id) == inputs:
                continue  # nothing changed: no model call, no prices
            built = build_proposals(brief, seats, partners, self._today())
            positioning, model_answered = self._positioning(
                brief_id, brief, built, partners
            )
            built = with_positioning(brief, built, positioning)
            self._storage.save_proposals(brief_id, list(built.proposals))
            if model_answered:
                # Otherwise the next build asks the model again.
                self._storage.save_build_inputs(brief_id, inputs)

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
    ) -> tuple[dict[int, tuple[PositioningPart, ...]], bool]:
        """Positioning for each Proposal that made the list and needs it, and
        whether the model answered. The model chooses what to price, once per
        build; if the call fails, each end is flown on the award flight's day."""
        needing = [
            (i, p) for i, p in enumerate(built.proposals) if needs_positioning(brief, p)
        ]
        if not needing:
            return {}, True
        proposals = [p for _, p in needing]
        model_answered = True
        try:
            picks = choose_positioning(self._model, brief, proposals)
        except ModelError:
            picks = [default_picks(brief, p) for p in proposals]
            model_answered = False
        pricer = PositioningPricer(
            brief,
            SavedPrices(self._positioning_prices, self._storage, self._clock),
            lambda origin, destination, day: self._award_flights(
                brief_id, brief, origin, destination, day
            ),
            partners,
        )
        parts = {
            i: pricer.parts(proposal, pick)
            for (i, proposal), pick in zip(needing, picks)
        }
        return parts, model_answered

    def _award_flights(
        self, brief_id: str, brief: Brief, origin: str, destination: str, day: date
    ) -> list[AwardSeat]:
        """Award seats for a Positioning flight, if the Brief's share of
        today's calls allows. The call is recorded like any other search."""
        share = self.call_share(brief_id)
        if share.used_today >= share.calls_a_day or len(self._calls_today()) >= DAILY_CALLS:
            return []
        search = AwardSearch(
            origin=origin,
            destination=destination,
            first_date=day,
            last_date=day,
            cabins=frozenset(
                cabin for group in brief.booking_groups for cabin in group.acceptable_cabins
            ),
        )
        at = self._clock.now()
        try:
            seats = self._award_source.search(search)
        except AwardSourceError:
            self._storage.record_search(
                SearchRecord(brief_id, search, at, outcome=Outcome.FAILED)
            )
            return []
        self._storage.record_search(
            SearchRecord(
                brief_id,
                search,
                at,
                outcome=Outcome.SEATS if seats else Outcome.NO_SEATS,
                seats_found=len(seats),
            )
        )
        return seats

    def send_alerts(self) -> dict[str, int]:
        """Email the Planner about each running Brief's Proposals that are new
        or worth a repeat, and send its weekly summary when one is due.
        Ended Briefs get neither. Returns how many emails each running Brief got."""
        sent = {}
        for brief_id, brief in self._running_briefs():
            decision = decide_alerts(
                brief,
                self._storage.proposals(brief_id),
                self._storage.alert_history(brief_id),
                now=self._clock.now(),
                to=self._planner_email,
                thread_link=self.thread_link(brief_id),
            )
            for email in decision.emails:
                self._mailer.send(email)
            # Saved only once sent, so a failed send is decided again next time.
            self._storage.save_alert_history(brief_id, decision.history)
            sent[brief_id] = len(decision.emails)
        return sent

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
        """Where the Brief's chat thread is."""
        return f"{self._app_url}/briefs/{brief_id}"

    def _end_briefs_past_arrive_by(self) -> None:
        for brief_id, brief in self._running_briefs():
            if self._today() > _last_day(brief):
                self._end(brief_id, EndReason.ARRIVE_BY_PASSED)

    def _today(self) -> date:
        return self._clock.now().astimezone(timezone.utc).date()

    def _calls_today(self) -> list[SearchRecord]:
        """Today's calls, by the UTC date of the clock."""
        today = self._today()
        return [
            record
            for record in self._storage.search_records()
            if record.at.astimezone(timezone.utc).date() == today
        ]

    def running_brief(self, brief_id: str) -> Brief | None:
        """The version of the Brief that runs, or None if none is approved
        or the Brief has ended."""
        return self._storage.brief(brief_id).runnable()

    def running_brief_ids(self) -> list[str]:
        """The IDs of Briefs with an approved version that haven't ended."""
        return [brief_id for brief_id, _ in self._running_briefs()]

    def _running_briefs(self) -> list[tuple[str, Brief]]:
        """Each Brief with an approved version, paired with its ID."""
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
        """A message from the Planner. The model reads it into values; code
        asks for whatever required value is still missing, or shows the Brief
        card once nothing is. A changed Brief is a new version to approve."""
        thread = self._storage.thread(thread_id).add(self._message(MessageKind.PLANNER, text))
        ended = self._ended(thread_id, thread)
        if ended is not None:
            note = f"This Brief has ended ({ended.value}). Start a new thread for a new Brief."
            self._storage.save_thread(thread_id, thread.add(self._message(MessageKind.NOTE, note)))
            return
        last = thread.last_question
        try:
            reply = self._model.respond(
                extraction_prompt(thread.draft, last.text if last else None, text, self._today())
            )
            values, vague = read_extraction(reply)
        except (ModelError, UnreadableReply):
            note = "Travel Scout couldn't read that just now. Please send it again."
            self._storage.save_thread(thread_id, thread.add(self._message(MessageKind.NOTE, note)))
            return
        draft = apply_extraction(thread.draft, values, text)
        changed = draft != thread.draft
        thread = replace(thread, draft=draft)
        asks = with_vague_words(missing(draft), vague)
        if asks:
            thread = thread.add(
                self._message(MessageKind.QUESTION, self._phrase(asks, text), asks=tuple(asks))
            )
        elif not changed and thread.card_version is not None:
            thread = thread.add(
                self._message(
                    MessageKind.NOTE,
                    "Nothing in the Brief changed. Its latest card is above.",
                )
            )
        else:
            brief = brief_from(draft, thread.owner_id)
            version = self._store_version(thread_id, thread, brief)
            thread = replace(thread, card_version=version).add(
                self._message(
                    MessageKind.BRIEF_CARD,
                    f"Here is the Brief, version {version}. "
                    "Nothing runs until you tap Approve.",
                    card=BriefCard(version, card_rows(brief)),
                )
            )
        self._storage.save_thread(thread_id, thread)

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
            try:
                self.approve(thread_id, version)
            except InvalidBrief as refused:
                reply = self._message(
                    MessageKind.NOT_APPROVED,
                    f"Version {version} can't be approved yet. Tell me what to change.",
                    version=version,
                    reasons=tuple(refused.reasons),
                )
            else:
                share = self.call_share(thread_id)
                reply = self._message(
                    MessageKind.APPROVED,
                    f"Version {version} approved. Searches start on the next run, "
                    f"within this Brief's share of {share.calls_a_day} calls a day.",
                    version=version,
                )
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
        elif approved is not None:
            status = ThreadStatus.RUNNING
        elif thread.card_version is not None:
            status = ThreadStatus.WAITING_FOR_APPROVAL
        else:
            status = ThreadStatus.DRAFTING
        share = self.call_share(thread_id)
        return ThreadView(
            thread_id=thread_id,
            owner_id=thread.owner_id,
            title=title_of(thread),
            status=status,
            messages=thread.messages,
            approved_version=approved,
            pending_version=(
                thread.card_version
                if ended is None and thread.card_version != approved
                else None
            ),
            calls_a_day=share.calls_a_day,
            calls_used_today=share.used_today,
            ended_because=ended.value if ended else None,
        )

    def threads(self, owner_id: str) -> list[ThreadView]:
        """The Planner's threads, newest first."""
        views = [self.thread(thread_id) for thread_id in self._storage.thread_ids()]
        return [view for view in reversed(views) if view.owner_id == owner_id]

    def _phrase(self, asks, text: str) -> str:
        """The model words the questions code chose; code's own wording if
        the call fails."""
        try:
            phrased = self._model.respond(question_prompt(asks, text)).strip()
        except ModelError:
            phrased = ""
        return phrased or default_question(asks)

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


def _last_day(brief: Brief) -> date:
    """The last UTC day the Brief runs: "arrive by" plus any Stretch on it."""
    return brief.arrive_by + timedelta(days=brief.arrive_by_stretch_days)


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
