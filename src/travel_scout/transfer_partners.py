"""The Transfer Partner list: which card programs move points into which
Loyalty Programs, and at what ratio. Kept by the Planner, shared by every
Booking Group."""

from dataclasses import dataclass
from datetime import date, timedelta

from travel_scout.brief import CardProgram

STALE_AFTER = timedelta(days=90)


@dataclass(frozen=True)
class TransferPartner:
    """One card program that moves points into one Loyalty Program.

    `card_points` card points become `program_points` program points; 1:1 by
    default.
    """

    card_program: CardProgram
    program: str  # the Loyalty Program as the award source names it, e.g. "aeroplan"
    card_points: int = 1
    program_points: int = 1


@dataclass(frozen=True)
class TransferPartnerList:
    partners: tuple[TransferPartner, ...]
    last_checked: date  # when the Planner last checked the list

    def programs_for(self, cards: frozenset[CardProgram]) -> frozenset[str]:
        """The Loyalty Programs any of these card programs transfer to."""
        return frozenset(p.program for p in self.partners if p.card_program in cards)

    def staleness_warning(self, today: date) -> str | None:
        """A warning when the list was last checked more than 90 days ago."""
        if today - self.last_checked <= STALE_AFTER:
            return None
        return (
            f"The Transfer Partner list was last checked on {self.last_checked}, "
            f"more than {STALE_AFTER.days} days ago. Recheck the ratios."
        )
