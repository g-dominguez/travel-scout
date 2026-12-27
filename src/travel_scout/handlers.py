"""Lambda entry points for the scheduled jobs. Each calls one Engine operation
and returns a short summary for the logs. No secret is ever in a summary.

- `pick_searches`: once a day, the model picks each running Brief's searches
  (skipped at the spend cap, which shows in the warnings)
- `run_searches`: through the day, searches within the call budget
- `build_proposals`: rebuilds each running Brief's Proposals (skipped at the
  spend cap)
"""

import logging

from travel_scout.engine import Engine
from travel_scout.hosted import hosted_engine

logger = logging.getLogger()
logger.setLevel(logging.INFO)

_engine: Engine | None = None


def engine() -> Engine:
    """One Engine per warm Lambda, so secrets read once are reused."""
    global _engine
    if _engine is None:
        _engine = hosted_engine()
    return _engine


def pick_searches(event, context) -> dict:
    e = engine()
    e.pick_searches()
    summary = {}
    for brief_id in e.running_brief_ids():
        picks = e.todays_searches(brief_id)
        summary[brief_id] = (
            {"picked": 0, "note": "no picks today; searches the Brief's own route"}
            if picks is None
            else {"picked": len(picks.searches), "refused": len(picks.rejected)}
        )
    return _done("pick_searches", summary, warnings=_spend(e))


def run_searches(event, context) -> dict:
    e = engine()
    e.run_due_searches()
    summary = {}
    for brief_id in e.running_brief_ids():
        share = e.call_share(brief_id)
        summary[brief_id] = {
            "calls_today": share.used_today,
            "calls_a_day": share.calls_a_day,
        }
    return _done("run_searches", summary)


def build_proposals(event, context) -> dict:
    e = engine()
    e.build_proposals()
    summary = {
        brief_id: {"proposals": len(e.proposals(brief_id))}
        for brief_id in e.running_brief_ids()
    }
    return _done("build_proposals", summary, warnings=_spend(e) + e.warnings())


def _spend(e: Engine) -> list[str]:
    """The spend cap warning, if the cap is reached or the spend unreadable."""
    warning = e.spend_warning()
    return [warning] if warning else []


def _done(job: str, summary: dict, warnings: list[str] = ()) -> dict:
    result = {"job": job, "briefs": summary, "warnings": list(warnings)}
    logger.info("%s finished: %s", job, result)
    return result
