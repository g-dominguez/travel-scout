"""The chat API: API Gateway HTTP API (payload format 2.0) in front of one
Lambda that calls the Engine. The Planner signs in through Travel Tabby (ADR
0005): API Gateway's JWT authorizer has already checked the Cognito ID token
from Travel Tabby's prod pool and web client. The Lambda checks the issuer and
client again and lets in only a verified email on Scout's Planner allow-list;
the token's `sub` is the Planner's owner ID.

The token also works on Travel Tabby's API, so it's never logged or stored
and never reaches the model: only the claims API Gateway passes on are read.

Routes (one thread per Brief; the thread's ID is the Brief's ID):

    GET  /briefs                    the Planner's threads, newest first
    POST /briefs                    {"text": prompt}: open a thread
    GET  /briefs/{briefId}          one thread
    POST /briefs/{briefId}/messages {"text": ...}: the Planner says something
    POST /briefs/{briefId}/approve  {"version": n}: Approve on a Brief card
    POST /briefs/{briefId}/booked   Booked: the Brief ends
    POST /briefs/{briefId}/pause    Pause: the Brief is off until resumed
    POST /briefs/{briefId}/stop     Pause's old name, kept until Travel Tabby
                                    switches its button (#87)
    POST /briefs/{briefId}/resume   Resume a paused Brief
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
import os
from dataclasses import dataclass

from travel_scout.chat import ThreadView
from travel_scout.codec import encode
from travel_scout.engine import Engine

logger = logging.getLogger()
logger.setLevel(logging.INFO)

ISSUER_VARIABLE = "TRAVEL_SCOUT_TOKEN_ISSUER"
CLIENT_ID_VARIABLE = "TRAVEL_SCOUT_TOKEN_CLIENT_ID"
PLANNER_EMAILS_VARIABLE = "TRAVEL_SCOUT_PLANNER_EMAILS"
"""The sign-in settings the stack gives the Lambda: Travel Tabby's pool and
web client, and Scout's own Planner allow-list (comma-separated)."""

MAX_TEXT = 4_000
"""Longest message accepted, so one message can't make a costly model call."""


@dataclass(frozen=True)
class SignIn:
    """Who may call: tokens from Travel Tabby's prod pool (`issuer`) for its
    web client (`client_id`), with a verified email on `planner_emails`
    (lowercased). An empty allow-list lets nobody in."""

    issuer: str
    client_id: str
    planner_emails: frozenset[str]


class _Refused(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def handler(event, context) -> dict:
    """The Lambda entry point."""
    from travel_scout.handlers import engine  # one Engine per warm Lambda

    response = handle(event, engine(), sign_in_from(os.environ))
    logger.info("%s -> %s", event.get("routeKey"), response["statusCode"])
    return response


def sign_in_from(environ) -> SignIn:
    """The sign-in settings. A missing one matches no token and no email."""
    emails = environ.get(PLANNER_EMAILS_VARIABLE, "").split(",")
    return SignIn(
        issuer=environ.get(ISSUER_VARIABLE, ""),
        client_id=environ.get(CLIENT_ID_VARIABLE, ""),
        planner_emails=frozenset(e.strip().lower() for e in emails if e.strip()),
    )


def handle(event: dict, engine: Engine, sign_in: SignIn) -> dict:
    try:
        owner_id = _owner(event, sign_in)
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
        elif route in ("POST /briefs/{briefId}/pause", "POST /briefs/{briefId}/stop"):
            engine.pause_thread(brief_id)
        elif route == "POST /briefs/{briefId}/resume":
            engine.resume_thread(brief_id)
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


def _owner(event: dict, sign_in: SignIn) -> str:
    """The signed-in Planner's owner ID: the token's `sub`, once its email is
    on the allow-list."""
    claims = (
        event.get("requestContext", {}).get("authorizer", {}).get("jwt", {}).get("claims", {})
    )
    owner_id = claims.get("sub")
    client = claims.get("aud") or claims.get("client_id")
    if (
        not owner_id
        or not sign_in.issuer
        or claims.get("iss") != sign_in.issuer
        or client != sign_in.client_id
    ):
        raise _Refused(401, "Not signed in")
    email = str(claims.get("email") or "").strip().lower()
    # API Gateway passes every claim as a string, so the boolean arrives as "true".
    verified = str(claims.get("email_verified")).lower() == "true"
    if not (email and verified and email in sign_in.planner_emails):
        raise _Refused(403, "This sign-in can't use Travel Scout")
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
