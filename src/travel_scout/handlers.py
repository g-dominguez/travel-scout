"""Lambda entry points for the scheduled jobs. Each calls one Engine operation
and returns a short summary for the logs. No secret is ever in a summary.

- `pick_searches`: once a day, the model picks each running Brief's searches
  (skipped at the spend cap, which shows in the warnings)
- `run_searches`: through the day, award searches within the call budget
  and cash searches within the daily allowance
- `build_proposals`: rebuilds each running Brief's Proposals (skipped at the
  spend cap)
- `send_alerts`: emails instant alerts and weekly summaries; invoked with
  `{"test_email": true}` it sends one test email to the Planner instead

Each summary also gives the Firecrawl credits the run spent, by use, and the
model tokens it used (`model_tokens`), so Bedrock's cost can be split by job.
"""

import logging

from travel_scout.engine import Engine
from travel_scout.hosted import hosted_jobs
from travel_scout.spend import FirecrawlCreditCounter, ModelTokenCounter

logger = logging.getLogger()
logger.setLevel(logging.INFO)

_engine: Engine | None = None
_credits: FirecrawlCreditCounter | None = None
_tokens: ModelTokenCounter | None = None


def engine() -> Engine:
    """One Engine per warm Lambda, so secrets read once are reused. Each call
    starts a run, so the credits and tokens tallies start from zero."""
    global _engine, _credits, _tokens
    if _engine is None or _credits is None:
        _engine, _credits, _tokens = hosted_jobs()
    _credits.start_run()
    if _tokens is not None:
        _tokens.start_run()
    return _engine


def pick_searches(event, context) -> dict:
    e = engine()
    e.pick_searches()
    summary = {}
    for brief_id in e.running_award_brief_ids():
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
    for brief_id in e.running_award_brief_ids():
        share = e.call_share(brief_id)
        summary[brief_id] = {
            "calls_today": share.used_today,
            "calls_a_day": share.calls_a_day,
        }
    for brief_id in e.running_cash_brief_ids():
        day = e.cash_day(brief_id)
        summary[brief_id] = {
            "cash_tries_today": day.tries,
            "cash_failed_today": day.failed,
            "cash_waiting_for_allowance": day.waiting_for_allowance,
            "cash_credits_today": day.credits_used,
            "no_cash_answer_yesterday": day.no_answer_yesterday,
        }
    return _done("run_searches", summary)


def build_proposals(event, context) -> dict:
    e = engine()
    e.build_proposals()
    summary = {
        brief_id: {"proposals": len(e.proposals(brief_id))}
        for brief_id in e.running_award_brief_ids()
    }
    return _done("build_proposals", summary, warnings=_spend(e) + e.warnings())


def _spend(e: Engine) -> list[str]:
    """The spend cap warning, if the cap is reached or the spend unreadable."""
    warning = e.spend_warning()
    return [warning] if warning else []


def send_alerts(event, context) -> dict:
    e = engine()
    if isinstance(event, dict) and event.get("test_email") is True:
        e.send_test_email()
        result = _done("send_alerts", {})
        result["test_email"] = "sent to the Planner"
        return result
    summary = {brief_id: {"emails": n} for brief_id, n in e.send_alerts().items()}
    return _done("send_alerts", summary)


def _done(job: str, summary: dict, warnings: list[str] = ()) -> dict:
    result = {
        "job": job,
        "briefs": summary,
        "warnings": list(warnings),
        "credits": _credits.this_run() if _credits else {},
        "model_tokens": _tokens.this_run() if _tokens else {},
    }
    logger.info("%s finished: %s", job, result)
    return result
