"""The two picks shown above a Brief's list: Fewest points and Least cash,
and the trade between them in plain dollars. See #38, decisions 4-8."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from travel_scout.brief import Brief
from travel_scout.proposal import Proposal, proposal_id
from travel_scout.trip_cost import TripCost, trip_cost


@dataclass(frozen=True)
class Pick:
    proposal_id: str
    cost: TripCost
    cabins: str | None = None  # set only when no Proposal books every first choice


@dataclass(frozen=True)
class Trade:
    """What Least cash costs next to Fewest points."""

    more_points: int  # best-card points
    saves_usd: Decimal


@dataclass(frozen=True)
class Picks:
    fewest_points: Pick | None
    least_cash: Pick | None
    trade: Trade | None


NO_PICKS = Picks(fewest_points=None, least_cash=None, trade=None)


def picks(proposals: Sequence[Proposal], brief: Brief, now: datetime) -> Picks:
    first = {g.label: g.acceptable_cabins[0] for g in brief.booking_groups}
    preferred = [
        p for p in proposals if all(c.cabin == first.get(c.booking_group) for c in p.choices)
    ]
    say_cabins = not preferred
    costed = [(p, trip_cost(p, now)) for p in preferred or proposals]
    fewest = min(
        (pc for pc in costed if pc[1].best_card_points is not None),
        key=lambda pc: (pc[1].best_card_points, *_known_first(pc[1].cash_usd), pc[0].stops),
        default=None,
    )
    cheapest = min(
        (pc for pc in costed if pc[1].cash_usd is not None),
        key=lambda pc: (pc[1].cash_usd, *_known_first(pc[1].best_card_points), pc[0].stops),
        default=None,
    )
    if fewest and cheapest and fewest[0] is cheapest[0]:
        cheapest = None
    return Picks(
        fewest_points=_pick(*fewest, say_cabins) if fewest else None,
        least_cash=_pick(*cheapest, say_cabins) if cheapest else None,
        trade=_trade(fewest[1], cheapest[1]) if fewest and cheapest else None,
    )


def _known_first(value):
    """A tie-break key where an unknown amount loses to any known one."""
    return (value is None, value or 0)


def _trade(fewest: TripCost, cheapest: TripCost) -> Trade | None:
    if fewest.cash_usd is None or cheapest.best_card_points is None:
        return None
    return Trade(
        more_points=cheapest.best_card_points - fewest.best_card_points,
        saves_usd=fewest.cash_usd - cheapest.cash_usd,
    )


def _pick(proposal: Proposal, cost: TripCost, say_cabins: bool) -> Pick:
    cabins = "; ".join(f"{c.booking_group}: {c.cabin.value}" for c in proposal.choices)
    return Pick(proposal_id(proposal), cost, cabins if say_cabins else None)
