"""The Engine: the one module the scheduled jobs and the chat API call.

It holds no state of its own between calls; everything lives in Storage.
"""

from dataclasses import dataclass
from datetime import date, timedelta, timezone

from travel_scout.brief import Brief, BriefHistory, EndReason
from travel_scout.ports import (
    AwardSearch,
    AwardSeat,
    AwardSource,
    AwardSourceError,
    Clock,
    Mailer,
    Model,
    Outcome,
    PositioningPrices,
    SearchRecord,
    SpendMeter,
    Storage,
)
from travel_scout.positioning import PositioningPricer, SavedPrices, choose_positioning
from travel_scout.proposal import PositioningPart, Proposal
from travel_scout.proposal_builder import (
    BuiltProposals,
    build_proposals,
    needs_positioning,
    with_positioning,
)
from travel_scout.transfer_partners import TransferPartnerList

NO_TRANSFER_PARTNERS = (
    "There is no Transfer Partner list yet, so no Proposals can be built."
)

DAILY_CALLS = 600
"""seats.aero calls a day for all Briefs together. The day resets at midnight UTC."""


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
    ) -> None:
        self._award_source = award_source
        self._positioning_prices = positioning_prices
        self._model = model
        self._mailer = mailer
        self._clock = clock
        self._storage = storage
        self._spend_meter = spend_meter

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
            search = AwardSearch(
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
            at = self._clock.now()
            try:
                seats = self._award_source.search(search)
            except AwardSourceError:
                # An outage says nothing about availability: keep the last
                # seats found and record the call as failed.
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
            self._storage.save_award_seats(brief_id, seats)

    def keep_transfer_partners(self, partners: TransferPartnerList) -> None:
        """The Planner's Transfer Partner list, replacing any kept before."""
        self._storage.save_transfer_partners(partners)

    def warnings(self) -> list[str]:
        """What the Planner should fix, such as a stale Transfer Partner list."""
        partners = self._storage.transfer_partners()
        if partners is None:
            return [NO_TRANSFER_PARTNERS]
        warning = partners.staleness_warning(self._today())
        return [warning] if warning else []

    def build_proposals(self) -> None:
        """Rebuild each running Brief's ranked Proposals from its latest seats.
        Without a Transfer Partner list no seat is bookable, so none are built."""
        partners = self._storage.transfer_partners()
        if partners is None:
            return
        for brief_id, brief in self._running_briefs():
            seats = self._storage.award_seats(brief_id)
            inputs = (brief, seats, partners)
            if self._storage.build_inputs(brief_id) == inputs:
                continue  # nothing changed: no model call, no prices
            built = build_proposals(brief, seats, partners, self._today())
            built = with_positioning(
                brief, built, self._positioning(brief_id, brief, built, partners)
            )
            self._storage.save_proposals(brief_id, list(built.proposals))
            self._storage.save_build_inputs(brief_id, inputs)

    def _positioning(
        self,
        brief_id: str,
        brief: Brief,
        built: BuiltProposals,
        partners: TransferPartnerList,
    ) -> dict[int, tuple[PositioningPart, ...]]:
        """Positioning for each Proposal that made the list and needs it. The
        model chooses what to price, once per build."""
        needing = [
            (i, p) for i, p in enumerate(built.proposals) if needs_positioning(brief, p)
        ]
        if not needing:
            return {}
        picks = choose_positioning(self._model, brief, [p for _, p in needing])
        pricer = PositioningPricer(
            brief,
            SavedPrices(self._positioning_prices, self._storage, self._clock),
            lambda origin, destination, day: self._award_flights(
                brief_id, brief, origin, destination, day
            ),
            partners,
        )
        return {
            i: pricer.parts(proposal, pick)
            for (i, proposal), pick in zip(needing, picks)
        }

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

    def _running_briefs(self) -> list[tuple[str, Brief]]:
        """Each Brief with an approved version, paired with its ID."""
        running = []
        for brief_id in self._storage.brief_ids():
            brief = self._storage.brief(brief_id).runnable()
            if brief is not None:
                running.append((brief_id, brief))
        return running

    def proposals(self, brief_id: str) -> list[Proposal]:
        """The Brief's current Proposals, as last built."""
        return self._storage.proposals(brief_id)


def _last_day(brief: Brief) -> date:
    """The last UTC day the Brief runs: "arrive by" plus any Stretch on it."""
    return brief.arrive_by + timedelta(days=brief.arrive_by_stretch_days)
