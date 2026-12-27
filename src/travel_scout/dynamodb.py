"""The DynamoDB storage adapter: the Storage port on one DynamoDB table.

Every item has a string partition key `pk` and sort key `sk`, and its value in
`data`, zlib-compressed JSON from `travel_scout.codec`:

- `BRIEF` / brief ID: the Brief's history (every version, approval, end)
- `BRIEF#{id}` / `SEATS`, `PROPOSALS`, `SEARCH_PICKS`, `ALERT_HISTORY`: the
  Brief's latest of each, replaced on save
- `TRANSFER_PARTNERS` / `LIST`: the Planner's Transfer Partner list
- `SEARCH_RECORD` / `{UTC time}#{random}`: one search, never changed, so a
  query in sort-key order gives the record oldest first

The table name comes from the TRAVEL_SCOUT_TABLE environment variable when
hosted. AWS credentials and the Region come from the usual boto3 sources.
"""

import json
import os
import uuid
import zlib
from datetime import UTC, datetime

from travel_scout.alerts import AlertHistory
from travel_scout.brief import BriefHistory
from travel_scout.codec import decode, encode
from travel_scout.ports import AwardSeat, SearchPicks, SearchRecord
from travel_scout.proposal import Proposal
from travel_scout.transfer_partners import TransferPartnerList

TABLE_VARIABLE = "TRAVEL_SCOUT_TABLE"
PARTITION_KEY = "pk"
SORT_KEY = "sk"

_BRIEFS = "BRIEF"
_SEARCH_RECORDS = "SEARCH_RECORD"
_TRANSFER_PARTNERS = "TRANSFER_PARTNERS"


def create_table(client, table_name: str) -> None:
    """Make a table with the key schema this adapter needs. For tests and
    local runs; the hosted table comes from the CDK stack."""
    client.create_table(
        TableName=table_name,
        KeySchema=[
            {"AttributeName": PARTITION_KEY, "KeyType": "HASH"},
            {"AttributeName": SORT_KEY, "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": PARTITION_KEY, "AttributeType": "S"},
            {"AttributeName": SORT_KEY, "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )


class DynamoDbStorage:
    def __init__(self, *, table_name: str | None = None, client=None) -> None:
        self._table = table_name or os.environ[TABLE_VARIABLE]
        self._client = client

    # --- Briefs -------------------------------------------------------------

    def add_brief(self, history: BriefHistory) -> str:
        # Sorts by when it was added, so Briefs come back in that order.
        brief_id = f"{datetime.now(UTC):%Y%m%d%H%M%S%f}-{uuid.uuid4().hex[:8]}"
        self._put(_BRIEFS, brief_id, history)
        return brief_id

    def brief(self, brief_id: str) -> BriefHistory:
        found = self._get(_BRIEFS, brief_id, BriefHistory)
        if found is None:
            raise KeyError(brief_id)
        return found

    def save_brief(self, brief_id: str, history: BriefHistory) -> None:
        self._put(_BRIEFS, brief_id, history)

    def brief_ids(self) -> list[str]:
        return [
            item[SORT_KEY]["S"]
            for item in self._query(_BRIEFS, ProjectionExpression=SORT_KEY)
        ]

    # --- What each Brief has found -------------------------------------------

    def save_award_seats(self, brief_id: str, seats: list[AwardSeat]) -> None:
        self._put(_of(brief_id), "SEATS", list(seats))

    def award_seats(self, brief_id: str) -> list[AwardSeat]:
        return list(self._get(_of(brief_id), "SEATS", tuple[AwardSeat, ...]) or [])

    def save_proposals(self, brief_id: str, proposals: list[Proposal]) -> None:
        self._put(_of(brief_id), "PROPOSALS", list(proposals))

    def proposals(self, brief_id: str) -> list[Proposal]:
        return list(self._get(_of(brief_id), "PROPOSALS", tuple[Proposal, ...]) or [])

    def save_search_picks(self, brief_id: str, picks: SearchPicks) -> None:
        self._put(_of(brief_id), "SEARCH_PICKS", picks)

    def search_picks(self, brief_id: str) -> SearchPicks | None:
        return self._get(_of(brief_id), "SEARCH_PICKS", SearchPicks)

    def save_alert_history(self, brief_id: str, history: AlertHistory) -> None:
        self._put(_of(brief_id), "ALERT_HISTORY", history)

    def alert_history(self, brief_id: str) -> AlertHistory:
        found = self._get(_of(brief_id), "ALERT_HISTORY", AlertHistory)
        return AlertHistory() if found is None else found

    # --- The search record -----------------------------------------------------

    def record_search(self, record: SearchRecord) -> None:
        at = record.at.astimezone(UTC).isoformat(timespec="microseconds")
        self._put(_SEARCH_RECORDS, f"{at}#{uuid.uuid4().hex[:8]}", record)

    def search_records(self) -> list[SearchRecord]:
        return [_unpack(SearchRecord, item) for item in self._query(_SEARCH_RECORDS)]

    # --- The Planner's Transfer Partner list ---------------------------------

    def save_transfer_partners(self, partners: TransferPartnerList) -> None:
        self._put(_TRANSFER_PARTNERS, "LIST", partners)

    def transfer_partners(self) -> TransferPartnerList | None:
        return self._get(_TRANSFER_PARTNERS, "LIST", TransferPartnerList)

    # --- Items ----------------------------------------------------------------

    def _put(self, pk: str, sk: str, value) -> None:
        self._dynamodb().put_item(
            TableName=self._table,
            Item={
                PARTITION_KEY: {"S": pk},
                SORT_KEY: {"S": sk},
                "data": {"B": _pack(value)},
            },
        )

    def _get(self, pk: str, sk: str, kind):
        item = (
            self._dynamodb()
            .get_item(
                TableName=self._table,
                Key={PARTITION_KEY: {"S": pk}, SORT_KEY: {"S": sk}},
                ConsistentRead=True,
            )
            .get("Item")
        )
        return None if item is None else _unpack(kind, item)

    def _query(self, pk: str, **extra):
        """Every item in the partition, in sort-key order, page by page."""
        paginator = self._dynamodb().get_paginator("query")
        pages = paginator.paginate(
            TableName=self._table,
            KeyConditionExpression=f"{PARTITION_KEY} = :pk",
            ExpressionAttributeValues={":pk": {"S": pk}},
            ConsistentRead=True,
            **extra,
        )
        for page in pages:
            yield from page["Items"]

    def _dynamodb(self):
        if self._client is None:
            import boto3  # only when hosted; tests pass a client

            self._client = boto3.client("dynamodb")
        return self._client


def _of(brief_id: str) -> str:
    """The partition holding what one Brief has found."""
    return f"BRIEF#{brief_id}"


def _pack(value) -> bytes:
    return zlib.compress(json.dumps(encode(value), separators=(",", ":")).encode())


def _unpack(kind, item):
    return decode(kind, json.loads(zlib.decompress(item["data"]["B"])))
