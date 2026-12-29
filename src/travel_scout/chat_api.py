"""The chat API: API Gateway HTTP API (payload format 2.0) in front of one
Lambda that calls the Engine. API Gateway's JWT authorizer has already checked
the Cognito access token; the token's `sub` is the Planner's owner ID.

Routes (one thread per Brief; the thread's ID is the Brief's ID):

    GET  /briefs                    the Planner's threads, newest first
    POST /briefs                    {"text": prompt}: open a thread
    GET  /briefs/{briefId}          one thread
    POST /briefs/{briefId}/messages {"text": ...}: the Planner says something
    POST /briefs/{briefId}/approve  {"version": n}: Approve on a Brief card
    POST /briefs/{briefId}/booked   Booked: the Brief ends
    POST /briefs/{briefId}/stop     Stop: the Brief ends
    POST /briefs/{briefId}/stretch/{number}  {"answer": "yes" | "no"}: answer
                                    a Stretch question
    POST /briefs/{briefId}/proposals/{proposalId}/open  open a Proposal: its
                                    seats are rechecked if the budget allows.
                                    A POST, since it may spend a call.

Every route that changes a thread answers with the whole thread, so the page
just redraws it. Messages are never logged: they name real Travelers.
"""

import base64
import json
import logging

from travel_scout.chat import ThreadView
from travel_scout.codec import encode
from travel_scout.engine import Engine

logger = logging.getLogger()
logger.setLevel(logging.INFO)

MAX_TEXT = 4_000
"""Longest message accepted, so one message can't make a costly model call."""


class _Refused(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def handler(event, context) -> dict:
    """The Lambda entry point."""
    from travel_scout.handlers import engine  # one Engine per warm Lambda

    response = handle(event, engine())
    logger.info("%s -> %s", event.get("routeKey"), response["statusCode"])
    return response


def handle(event: dict, engine: Engine) -> dict:
    try:
        owner_id = _owner(event)
        route = event.get("routeKey", "")
        brief_id = (event.get("pathParameters") or {}).get("briefId", "")
        if route == "GET /briefs":
            return _ok({"threads": [_summary(t) for t in engine.threads(owner_id)]})
        if route == "POST /briefs":
            thread_id = engine.start_thread(owner_id=owner_id, prompt=_text(event))
            return _ok(_view(engine.thread(thread_id)), status=201)
        thread = _own_thread(engine, brief_id, owner_id)
        if route == "GET /briefs/{briefId}":
            return _ok(_view(thread))
        if route == "POST /briefs/{briefId}/messages":
            engine.say(brief_id, _text(event))
        elif route == "POST /briefs/{briefId}/approve":
            engine.approve_thread(brief_id, _version(event))
        elif route == "POST /briefs/{briefId}/booked":
            engine.booked_thread(brief_id)
        elif route == "POST /briefs/{briefId}/stop":
            engine.stop_thread(brief_id)
        elif route == "POST /briefs/{briefId}/stretch/{number}":
            yes = _answer(event)
            try:
                engine.answer_stretch(brief_id, _number(event), yes=yes)
            except KeyError:
                raise _Refused(404, "No such question") from None
        elif route == "POST /briefs/{briefId}/proposals/{proposalId}/open":
            proposal_id = (event.get("pathParameters") or {}).get("proposalId", "")
            try:
                opened = engine.open_proposal(brief_id, proposal_id)
            except KeyError:
                raise _Refused(404, "No such Proposal") from None
            share = engine.call_share(brief_id)
            return _ok(
                encode(opened)
                | {"calls_a_day": share.calls_a_day, "calls_used_today": share.used_today}
            )
        else:
            raise _Refused(404, "No such route")
        return _ok(_view(engine.thread(brief_id)))
    except _Refused as refused:
        return _response(refused.status, {"message": str(refused)})


def _owner(event: dict) -> str:
    claims = (
        event.get("requestContext", {}).get("authorizer", {}).get("jwt", {}).get("claims", {})
    )
    owner_id = claims.get("sub")
    if not owner_id:
        raise _Refused(401, "Not signed in")
    return owner_id


def _own_thread(engine: Engine, brief_id: str, owner_id: str) -> ThreadView:
    """The thread, if it is this Planner's. Another owner's looks the same as
    none at all."""
    try:
        thread = engine.thread(brief_id)
    except KeyError:
        raise _Refused(404, "No such Brief") from None
    if thread.owner_id != owner_id:
        raise _Refused(404, "No such Brief")
    return thread


def _body(event: dict) -> dict:
    raw = event.get("body") or ""
    if event.get("isBase64Encoded"):
        raw = base64.b64decode(raw).decode()
    try:
        body = json.loads(raw)
    except json.JSONDecodeError:
        raise _Refused(400, "The body isn't JSON") from None
    if not isinstance(body, dict):
        raise _Refused(400, "The body isn't a JSON object")
    return body


def _text(event: dict) -> str:
    text = _body(event).get("text")
    if not isinstance(text, str) or not text.strip():
        raise _Refused(400, "Say something first")
    if len(text) > MAX_TEXT:
        raise _Refused(400, f"Keep a message under {MAX_TEXT:,} characters")
    return text.strip()


def _version(event: dict) -> int:
    version = _body(event).get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise _Refused(400, "Approve needs the card's version")
    return version


def _number(event: dict) -> int:
    number = (event.get("pathParameters") or {}).get("number", "")
    if not number.isdigit():
        raise _Refused(404, "No such question")
    return int(number)


def _answer(event: dict) -> bool:
    answer = _body(event).get("answer")
    if answer not in ("yes", "no"):
        raise _Refused(400, 'Answer "yes" or "no"')
    return answer == "yes"


def _view(thread: ThreadView) -> dict:
    return encode(thread)


def _summary(thread: ThreadView) -> dict:
    return {
        "thread_id": thread.thread_id,
        "title": thread.title,
        "status": thread.status.value,
        "pending_version": thread.pending_version,
    }


def _ok(body: dict, status: int = 200) -> dict:
    return _response(status, body)


def _response(status: int, body: dict) -> dict:
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json", "cache-control": "no-store"},
        "body": json.dumps(body),
    }
