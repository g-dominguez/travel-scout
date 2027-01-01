"""A command line for the Planner until the chat exists (issue #14): keep the
Transfer Partner list, add and approve a Brief, see what a Brief has found,
and pause or resume it. Runs on a laptop against the hosted table with the caller's own
AWS credentials. It never searches, calls the model or sends email.

Approving or resuming a Brief turns the busy jobs on, like the chat does. Their
rule names come from the stack's BusyRules output (`--stack`, default
TravelScout), read with the same credentials. If that fails, the Brief is
still approved and the daily check at 00:05 UTC turns the jobs on.

    uv run python -m travel_scout.admin --table TABLE keep-transfer-partners FILE
    uv run python -m travel_scout.admin --table TABLE add-brief FILE
    uv run python -m travel_scout.admin --table TABLE show BRIEF_ID
    uv run python -m travel_scout.admin --table TABLE pause BRIEF_ID
    uv run python -m travel_scout.admin --table TABLE resume BRIEF_ID
    uv run python -m travel_scout.admin --table TABLE rekey-owner OLD_ID NEW_ID [--write]

`rekey-owner` moves every thread, Brief and Cash Brief (all versions) from
one owner ID to another, once, for the move to Travel Tabby's sign-in (issue
#79). Without --write it only counts what it would move.

FILE is JSON in the shape `travel_scout.codec` writes; see docs/examples/.
"""

import argparse
import json
import sys
from datetime import UTC, datetime

from dataclasses import replace

from travel_scout.brief import Brief, BriefHistory, CashBrief, InvalidBrief
from travel_scout.codec import decode
from travel_scout.dynamodb import DynamoDbStorage
from travel_scout.engine import Engine
from travel_scout.eventbridge import EventBridgeSchedules
from travel_scout.transfer_partners import TransferPartnerList


class _NotUsed:
    """Stands in for every port the command line has no need of."""

    def __getattr__(self, name):
        raise RuntimeError(f"The admin command line doesn't use {name}.")


class _Clock:
    def now(self) -> datetime:
        return datetime.now(UTC)


DEFAULT_STACK = "TravelScout"
BUSY_RULES_OUTPUT = "BusyRules"


def busy_rules_from_stack(stack_name: str, *, client=None) -> tuple[str, ...]:
    """The busy jobs' rule names from the stack's BusyRules output, or none
    if the stack can't be read (the approval then says so)."""
    from botocore.exceptions import BotoCoreError, ClientError

    try:
        if client is None:
            import boto3

            client = boto3.client("cloudformation")
        [stack] = client.describe_stacks(StackName=stack_name)["Stacks"]
    except (BotoCoreError, ClientError, ValueError):
        return ()
    for output in stack.get("Outputs", []):
        if output.get("OutputKey") == BUSY_RULES_OUTPUT:
            return tuple(n for n in output.get("OutputValue", "").split(",") if n)
    return ()


def engine_on(storage, schedules=None) -> Engine:
    unused = _NotUsed()
    return Engine(
        award_source=unused,
        positioning_prices=unused,
        model=unused,
        mailer=unused,
        clock=_Clock(),
        storage=storage,
        spend_meter=unused,
        planner_email="",
        app_url="",
        schedules=schedules,
    )


def run(argv: list[str], storage=None, out=sys.stdout, schedules=None) -> int:
    """`storage` and `schedules` stand in for the hosted ones in tests; with
    a stand-in storage and no schedules, approval switches nothing."""
    parser = argparse.ArgumentParser(prog="travel_scout.admin")
    parser.add_argument("--table", required=storage is None)
    parser.add_argument("--stack", default=DEFAULT_STACK)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("keep-transfer-partners").add_argument("file")
    commands.add_parser("add-brief").add_argument("file")
    commands.add_parser("show").add_argument("brief_id")
    commands.add_parser("pause").add_argument("brief_id")
    commands.add_parser("resume").add_argument("brief_id")
    rekey = commands.add_parser("rekey-owner")
    rekey.add_argument("old_owner_id")
    rekey.add_argument("new_owner_id")
    rekey.add_argument("--write", action="store_true")
    args = parser.parse_args(argv)

    if storage is None:
        storage = DynamoDbStorage(table_name=args.table)
    if args.command == "rekey-owner":
        return _rekey_owner(storage, args.old_owner_id, args.new_owner_id, args.write, out)
        if schedules is None and args.command in ("add-brief", "resume"):
            schedules = EventBridgeSchedules(busy_rules_from_stack(args.stack))
    engine = engine_on(storage, schedules)
    if args.command == "keep-transfer-partners":
        engine.keep_transfer_partners(decode(TransferPartnerList, _read(args.file)))
        print("Transfer Partner list kept.", file=out)
    elif args.command == "add-brief":
        brief_id = engine.draft(decode(Brief, _read(args.file)))
        try:
            jobs_on = engine.approve(brief_id, version=1)
        except InvalidBrief as e:
            print(f"Brief {brief_id} stored but not approved:", file=out)
            for reason in e.reasons:
                print(f"- {reason}", file=out)
            return 1
        print(f"Brief {brief_id} approved and running.", file=out)
        if not jobs_on:
            print(
                "The jobs couldn't be turned on from here; searches start after "
                "the next daily check at 00:05 UTC.",
                file=out,
            )
    elif args.command == "show":
        _show(engine, args.brief_id, out)
    elif args.command == "pause":
        engine.pause(args.brief_id)
        print(f"Brief {args.brief_id} paused.", file=out)
    elif args.command == "resume":
        try:
            jobs_on = engine.resume(args.brief_id)
        except InvalidBrief as e:
            print(f"Brief {args.brief_id} can't resume:", file=out)
            for reason in e.reasons:
                print(f"- {reason}", file=out)
            return 1
        print(f"Brief {args.brief_id} resumed.", file=out)
        if not jobs_on:
            print(
                "The jobs couldn't be turned on from here; searches start after "
                "the next daily check at 00:05 UTC.",
                file=out,
            )
    return 0


def _rekey_owner(storage, old: str, new: str, write: bool, out) -> int:
    """Move every thread and Brief owned by `old` to `new`. Prints counts
    only: neither ID nor any content."""
    if not old.strip() or not new.strip() or old == new:
        print("Give two different, non-empty owner IDs.", file=out)
        return 2
    threads = briefs = cash_briefs = 0
    for thread_id in storage.thread_ids():
        thread = storage.thread(thread_id)
        if thread.owner_id == old:
            threads += 1
            if write:
                storage.save_thread(thread_id, replace(thread, owner_id=new))
    for brief_id in storage.brief_ids():
        history = storage.brief(brief_id)
        if not any(v.owner_id == old for v in history.versions):
            continue
        if isinstance(history.versions[0], CashBrief):
            cash_briefs += 1
        else:
            briefs += 1
        if write:
            moved = BriefHistory.restore(
                tuple(
                    replace(v, owner_id=new) if v.owner_id == old else v
                    for v in history.versions
                ),
                history.approved_version,
                history.ended_because,
                paused=history.paused,
            )
            storage.save_brief(brief_id, moved)
    counts = (
        f"{_count(threads, 'thread')}, {_count(briefs, 'Brief')} "
        f"and {_count(cash_briefs, 'Cash Brief')}"
    )
    if write:
        print(f"Moved {counts}.", file=out)
    else:
        print(f"Would move {counts}. Nothing written; add --write to move them.", file=out)
    return 0


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def _show(engine: Engine, brief_id: str, out) -> None:
    ended = engine.ended_because(brief_id)
    state = (
        f"ended, {ended.value}" if ended
        else "paused" if engine.paused(brief_id)
        else "running"
    )
    print(f"Brief {brief_id}: {state}", file=out)
    share = engine.call_share(brief_id)
    print(f"Calls today: {share.used_today} of {share.calls_a_day}", file=out)
    picks = engine.todays_searches(brief_id)
    if picks is None:
        print("Search picks today: none", file=out)
    else:
        print(
            f"Search picks today: {len(picks.searches)} kept, "
            f"{len(picks.rejected)} refused",
            file=out,
        )
        for search in picks.searches:
            print(
                f"- {search.route}, "
                f"{search.first_date} to {search.last_date}",
                file=out,
            )
    records = engine.search_record(brief_id)
    print(f"Searches recorded in the last 14 days: {len(records)}", file=out)
    for record in records[-5:]:
        print(
            f"- {record.at:%Y-%m-%d %H:%M} UTC {record.search.route}: "
            f"{record.outcome.value}",
            file=out,
        )
    proposals = engine.proposals(brief_id)
    print(f"Proposals: {len(proposals)}", file=out)
    for proposal in proposals[:5]:
        print(f"- {proposal.flight_line}, {proposal.points:,} points", file=out)
    for warning in engine.warnings():
        print(f"Warning: {warning}", file=out)


def _read(path: str):
    with open(path) as f:
        return json.load(f)


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
