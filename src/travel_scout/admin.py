"""A command line for the Planner until the chat exists (issue #14): keep the
Transfer Partner list, add and approve a Brief, see what a Brief has found,
and stop it. Runs on a laptop against the hosted table with the caller's own
AWS credentials. It never searches, calls the model or sends email.

    uv run python -m travel_scout.admin --table TABLE keep-transfer-partners FILE
    uv run python -m travel_scout.admin --table TABLE add-brief FILE
    uv run python -m travel_scout.admin --table TABLE show BRIEF_ID
    uv run python -m travel_scout.admin --table TABLE stop BRIEF_ID

FILE is JSON in the shape `travel_scout.codec` writes; see docs/examples/.
"""

import argparse
import json
import sys
from datetime import UTC, datetime

from travel_scout.brief import Brief, InvalidBrief
from travel_scout.codec import decode
from travel_scout.dynamodb import DynamoDbStorage
from travel_scout.engine import Engine
from travel_scout.transfer_partners import TransferPartnerList


class _NotUsed:
    """Stands in for every port the command line has no need of."""

    def __getattr__(self, name):
        raise RuntimeError(f"The admin command line doesn't use {name}.")


class _Clock:
    def now(self) -> datetime:
        return datetime.now(UTC)


def engine_on(storage) -> Engine:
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
    )


def run(argv: list[str], storage=None, out=sys.stdout) -> int:
    parser = argparse.ArgumentParser(prog="travel_scout.admin")
    parser.add_argument("--table", required=storage is None)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("keep-transfer-partners").add_argument("file")
    commands.add_parser("add-brief").add_argument("file")
    commands.add_parser("show").add_argument("brief_id")
    commands.add_parser("stop").add_argument("brief_id")
    args = parser.parse_args(argv)

    engine = engine_on(storage or DynamoDbStorage(table_name=args.table))
    if args.command == "keep-transfer-partners":
        engine.keep_transfer_partners(decode(TransferPartnerList, _read(args.file)))
        print("Transfer Partner list kept.", file=out)
    elif args.command == "add-brief":
        brief_id = engine.draft(decode(Brief, _read(args.file)))
        try:
            engine.approve(brief_id, version=1)
        except InvalidBrief as e:
            print(f"Brief {brief_id} stored but not approved:", file=out)
            for reason in e.reasons:
                print(f"- {reason}", file=out)
            return 1
        print(f"Brief {brief_id} approved and running.", file=out)
    elif args.command == "show":
        _show(engine, args.brief_id, out)
    elif args.command == "stop":
        engine.stop(args.brief_id)
        print(f"Brief {args.brief_id} stopped.", file=out)
    return 0


def _show(engine: Engine, brief_id: str, out) -> None:
    ended = engine.ended_because(brief_id)
    print(f"Brief {brief_id}: {'ended, ' + ended.value if ended else 'running'}", file=out)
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
                f"- {search.origin} to {search.destination}, "
                f"{search.first_date} to {search.last_date}",
                file=out,
            )
    records = engine.search_record(brief_id)
    print(f"Searches recorded in the last 14 days: {len(records)}", file=out)
    for record in records[-5:]:
        print(
            f"- {record.at:%Y-%m-%d %H:%M} UTC {record.search.origin} to "
            f"{record.search.destination}: {record.outcome.value}",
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
