"""The Engine: the one module the scheduled jobs and the chat API call.

It holds no state of its own between calls; everything lives in Storage.
"""

from travel_scout.brief import Brief, BriefHistory
from travel_scout.ports import (
    AwardSearch,
    AwardSource,
    Clock,
    Mailer,
    Model,
    PositioningPrices,
    SpendMeter,
    Storage,
)
from travel_scout.proposal import GroupChoice, Proposal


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

    def run_due_searches(self) -> None:
        for brief_id, brief in self._running_briefs():
            seats = self._award_source.search(
                AwardSearch(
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
            )
            self._storage.save_award_seats(brief_id, seats)

    def build_proposals(self) -> None:
        for brief_id, brief in self._running_briefs():
            [group] = brief.booking_groups
            proposals = [
                Proposal(
                    origin=seat.origin,
                    destination=seat.destination,
                    departs_on=seat.departs_on,
                    choices=(
                        GroupChoice(
                            booking_group=group.label,
                            cabin=seat.cabin,
                            program=seat.program,
                            points_per_seat=seat.points_per_seat,
                            taxes_per_seat=seat.taxes_per_seat,
                        ),
                    ),
                )
                for seat in self._storage.award_seats(brief_id)
            ]
            self._storage.save_proposals(brief_id, proposals)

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
