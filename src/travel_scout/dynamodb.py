"""The DynamoDB storage adapter: the Storage port on one DynamoDB table.

Every item has a string partition key `pk` and sort key `sk`, and its value in
`data`, zlib-compressed JSON from `travel_scout.codec`:

- `BRIEF` / brief ID: the Brief's history (every version, approval, end)
- `BRIEF#{id}` / `PROPOSALS`, `SEARCH_PICKS`, `ALERT_HISTORY`: the Brief's
  latest of each, replaced on save
- `BRIEF#{id}` / `SEATS#{the search as JSON}`: the seats one search last
  found for the Brief, replaced when that search runs again
- `TRANSFER_PARTNERS` / `LIST`: the Planner's Transfer Partner list
- `BRIEF#{id}` / `BUILD_INPUTS`: what its Proposals were last built from
- `BRIEF#{id}` / `STRETCH#{number, 6 digits}`: one Stretch question and its
  answer, if any. The build job adds them and the chat answers them, so
  neither writes the other's items
- `POSITIONING_PRICE` / the lookup's key as JSON: a saved Positioning price
  and when it was saved. `expires_at` (epoch seconds) lets DynamoDB's TTL
  remove it once no lookup would reuse it.
- `THREAD` / thread ID: one Brief's chat thread. Its Brief, once it has one,
  is stored under the same ID in `BRIEF`
- `SEARCH_RECORD` / `{UTC time}#{random}`: one search, never changed, so a
  query in sort-key order gives the record oldest first, and a key range
  reads only the records since a given time. `expires_at` lets DynamoDB's
  TTL remove a record 30 days after its search. Records saved before
  `expires_at` was added have none and stay, but no query reads that far back
- `CASH_SEARCH_RECORD` / `{UTC time}#{random}`: one try of a cash search, for
  any Brief, never changed; it expires like a search record
- `BRIEF#{id}` / `CASH_RESULT#{seen at, UTC}#{departure date}#{cabin}#{route}`:
  what one good cash search returned, in the order seen. It expires 30 days
  after it was seen
- `BRIEF#{id}` / `CASH_NOTICE#{notice}`: that the Brief was told something
  once, such as "allowance 2027-05-04". It expires after a week

The table name comes from the TRAVEL_SCOUT_TABLE environment variable when
hosted. AWS credentials and the Region come from the usual boto3 sources.
"""

import json
import os
import uuid
import zlib
from datetime import UTC, date, datetime, timedelta

from travel_scout.alerts import AlertHistory
from travel_scout.brief import Brief, BriefHistory
from travel_scout.chat import StretchQuestion, Thread
from travel_scout.codec import decode, encode
from travel_scout.ports import (
    AwardSearch,
    AwardSeat,
    CashResult,
    CashSearchRecord,
    Fare,
    FoundSeats,
    Price,
    SearchPicks,
    SearchRecord,
)
from travel_scout.proposal import Proposal
from travel_scout.transfer_partners import TransferPartnerList

TABLE_VARIABLE = "TRAVEL_SCOUT_TABLE"
PARTITION_KEY = "pk"
SORT_KEY = "sk"

_BRIEFS = "BRIEF"
_THREADS = "THREAD"
_SEARCH_RECORDS = "SEARCH_RECORD"
_TRANSFER_PARTNERS = "TRANSFER_PARTNERS"
_POSITIONING_PRICES = "POSITIONING_PRICE"
TTL_ATTRIBUTE = "expires_at"
_CASH_SEARCH_RECORDS = "CASH_SEARCH_RECORD"
_SEATS = "SEATS#"
_CASH_RESULT = "CASH_RESULT#"
_CASH_NOTICE = "CASH_NOTICE#"
_STRETCH = "STRETCH#"

RECORDS_LAND_WITHIN = timedelta(minutes=15)
"""Longest a search can take between its recorded time and being saved. Far
above any award source call's timeout."""

SEARCH_RECORDS_KEPT = timedelta(days=30)
"""How long DynamoDB's TTL keeps a search record. Longer than any caller
reads back (the Engine's SEARCH_RECORD_SHOWN)."""

CASH_RESULTS_KEPT = timedelta(days=30)
CASH_NOTICES_KEPT = timedelta(days=7)

POSITIONING_PRICES_KEPT = timedelta(days=8)
"""Longer than any saved price is reused (train estimates, 7 days)."""

BuildInputs = tuple[Brief, list[AwardSeat], TransferPartnerList]
"""What the Engine compares to decide whether a Brief's Proposals need a rebuild."""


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
        # Records already read, by sort key: every record from
        # `_records_since` on, as of the last read. After the first read only
        # recent records are read again, which keeps a warm Lambda's reads small.
        self._records: dict[str, SearchRecord] = {}
        self._records_since: str | None = None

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

    # --- Chat threads -------------------------------------------------------

    def add_thread(self, thread: Thread) -> str:
        # The same ID form as a Brief's, since the thread's Brief takes its ID.
        thread_id = f"{datetime.now(UTC):%Y%m%d%H%M%S%f}-{uuid.uuid4().hex[:8]}"
        self._put(_THREADS, thread_id, thread)
        return thread_id

    def thread(self, thread_id: str) -> Thread:
        found = self._get(_THREADS, thread_id, Thread)
        if found is None:
            raise KeyError(thread_id)
        return found

    def save_thread(self, thread_id: str, thread: Thread) -> None:
        self._put(_THREADS, thread_id, thread)

    def thread_ids(self) -> list[str]:
        return [
            item[SORT_KEY]["S"]
            for item in self._query(_THREADS, ProjectionExpression=SORT_KEY)
        ]

    # --- What each Brief has found -------------------------------------------

    def save_found_seats(self, brief_id: str, found: FoundSeats) -> None:
        self._put(_of(brief_id), _seats_key(found.search), found)

    def drop_found_seats(self, brief_id: str, search: AwardSearch) -> None:
        self._dynamodb().delete_item(
            TableName=self._table,
            Key={
                PARTITION_KEY: {"S": _of(brief_id)},
                SORT_KEY: {"S": _seats_key(search)},
            },
        )

    def found_seats(self, brief_id: str) -> list[FoundSeats]:
        return [
            _unpack(FoundSeats, item)
            for item in self._query(_of(brief_id), starting=_SEATS)
        ]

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

    def save_stretch_question(self, brief_id: str, question: StretchQuestion) -> None:
        self._put(_of(brief_id), f"{_STRETCH}{question.number:06d}", question)

    def stretch_questions(self, brief_id: str) -> list[StretchQuestion]:
        return [
            _unpack(StretchQuestion, item)
            for item in self._query(_of(brief_id), starting=_STRETCH)
        ]

    def save_build_inputs(self, brief_id: str, inputs: BuildInputs) -> None:
        brief, seats, partners = inputs
        self._put(_of(brief_id), "BUILD_INPUTS", (brief, list(seats), partners))

    def build_inputs(self, brief_id: str) -> BuildInputs | None:
        return self._get(_of(brief_id), "BUILD_INPUTS", BuildInputs)

    def save_builds_short(self, brief_id: str, count: int) -> None:
        self._put(_of(brief_id), "BUILDS_SHORT", count)

    def builds_short(self, brief_id: str) -> int:
        return self._get(_of(brief_id), "BUILDS_SHORT", int) or 0

    # --- Saved Positioning prices ----------------------------------------------

    def save_positioning_price(
        self,
        key: tuple,
        value: list[Fare] | list[AwardSeat] | Price | None,
        saved_at: datetime,
    ) -> None:
        expires = saved_at + POSITIONING_PRICES_KEPT
        self._put(
            _POSITIONING_PRICES,
            _key_text(key),
            (value, saved_at),
            expires_at=int(expires.timestamp()),
        )

    def positioning_price(
        self, key: tuple
    ) -> tuple[list[Fare] | list[AwardSeat] | Price | None, datetime] | None:
        item = self._get_item(_POSITIONING_PRICES, _key_text(key))
        if item is None:
            return None
        value, saved_at = _unpack_json(item)
        # Flight lookups find a list of fares, connecting-leg award lookups a
        # list of seats; the others one price or none.
        kinds = {"flight_fares": list[Fare], "award_flights": list[AwardSeat]}
        kind = kinds.get(key[0], Price | None)
        return decode(kind, value), decode(datetime, saved_at)

    # --- The search record -----------------------------------------------------

    def record_search(self, record: SearchRecord) -> None:
        expires = record.at + SEARCH_RECORDS_KEPT
        self._put(
            _SEARCH_RECORDS,
            f"{_time_key(record.at)}#{uuid.uuid4().hex[:8]}",
            record,
            expires_at=int(expires.timestamp()),
        )

    def search_records(self, since: datetime) -> list[SearchRecord]:
        since_key = _time_key(since)
        if self._records_since is None or since_key < self._records_since:
            # Nothing kept reaches back that far: read from `since` on.
            after = since_key
            self._records_since = since_key
        else:
            # A job takes the time before its call and records the search
            # after it returns, so a record can land behind newer ones. Read
            # back far enough to catch those.
            after = self._records_since
            if self._records:
                latest = datetime.fromisoformat(max(self._records).split("#")[0])
                after = max(after, _time_key(latest - RECORDS_LAND_WITHIN))
        for item in self._query(_SEARCH_RECORDS, after=after):
            self._records[item[SORT_KEY]["S"]] = _unpack(SearchRecord, item)
        return [self._records[key] for key in sorted(self._records) if key > since_key]

    # --- Cash searches ------------------------------------------------------

    def record_cash_search(self, record: CashSearchRecord) -> None:
        self._put(
            _CASH_SEARCH_RECORDS,
            f"{_time_key(record.at)}#{uuid.uuid4().hex[:8]}",
            record,
            expires_at=int((record.at + SEARCH_RECORDS_KEPT).timestamp()),
        )

    def cash_search_records(self, since: datetime) -> list[CashSearchRecord]:
        # A few dozen tries a day, so each call reads them afresh.
        return [
            _unpack(CashSearchRecord, item)
            for item in self._query(_CASH_SEARCH_RECORDS, after=_time_key(since))
        ]

    def save_cash_result(self, brief_id: str, result: CashResult) -> None:
        search = result.search
        key = (
            f"{_CASH_RESULT}{_time_key(result.seen_at)}#{search.on.isoformat()}"
            f"#{search.cabin.value}#{search.origin}#{search.destination}"
        )
        self._put(
            _of(brief_id),
            key,
            result,
            expires_at=int((result.seen_at + CASH_RESULTS_KEPT).timestamp()),
        )

    def cash_results(self, brief_id: str) -> list[CashResult]:
        return [
            _unpack(CashResult, item)
            for item in self._query(_of(brief_id), starting=_CASH_RESULT)
        ]

    def add_cash_notice(self, brief_id: str, notice: str) -> bool:
        expires = datetime.now(UTC) + CASH_NOTICES_KEPT
        try:
            self._dynamodb().put_item(
                TableName=self._table,
                Item={
                    PARTITION_KEY: {"S": _of(brief_id)},
                    SORT_KEY: {"S": _CASH_NOTICE + notice},
                    TTL_ATTRIBUTE: {"N": str(int(expires.timestamp()))},
                },
                ConditionExpression=f"attribute_not_exists({PARTITION_KEY})",
            )
        except self._dynamodb().exceptions.ConditionalCheckFailedException:
            return False
        return True

    # --- The Planner's Transfer Partner list ---------------------------------

    def save_transfer_partners(self, partners: TransferPartnerList) -> None:
        self._put(_TRANSFER_PARTNERS, "LIST", partners)

    def transfer_partners(self) -> TransferPartnerList | None:
        return self._get(_TRANSFER_PARTNERS, "LIST", TransferPartnerList)

    # --- Items ----------------------------------------------------------------

    def _put(self, pk: str, sk: str, value, expires_at: int | None = None) -> None:
        item = {
            PARTITION_KEY: {"S": pk},
            SORT_KEY: {"S": sk},
            "data": {"B": _pack(encode(value))},
        }
        if expires_at is not None:
            item[TTL_ATTRIBUTE] = {"N": str(expires_at)}
        self._dynamodb().put_item(TableName=self._table, Item=item)

    def _get(self, pk: str, sk: str, kind):
        item = self._get_item(pk, sk)
        return None if item is None else _unpack(kind, item)

    def _get_item(self, pk: str, sk: str) -> dict | None:
        return (
            self._dynamodb()
            .get_item(
                TableName=self._table,
                Key={PARTITION_KEY: {"S": pk}, SORT_KEY: {"S": sk}},
                ConsistentRead=True,
            )
            .get("Item")
        )

    def _query(
        self, pk: str, after: str | None = None, starting: str | None = None, **extra
    ):
        """Every item in the partition, in sort-key order, page by page. With
        `after`, only items whose sort key comes after it; with `starting`,
        only those whose sort key starts with it."""
        condition = f"{PARTITION_KEY} = :pk"
        values = {":pk": {"S": pk}}
        if after is not None:
            condition += f" AND {SORT_KEY} > :after"
            values[":after"] = {"S": after}
        if starting is not None:
            condition += f" AND begins_with({SORT_KEY}, :starting)"
            values[":starting"] = {"S": starting}
        paginator = self._dynamodb().get_paginator("query")
        pages = paginator.paginate(
            TableName=self._table,
            KeyConditionExpression=condition,
            ExpressionAttributeValues=values,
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


def _time_key(at: datetime) -> str:
    """A time as the start of a search record's sort key."""
    return at.astimezone(UTC).isoformat(timespec="microseconds")


def _of(brief_id: str) -> str:
    """The partition holding what one Brief has found."""
    return f"BRIEF#{brief_id}"


def _seats_key(search: AwardSearch) -> str:
    """The sort key of what one search found: the search itself as JSON."""
    return _SEATS + json.dumps(encode(search), separators=(",", ":"), sort_keys=True)


def _pack(encoded) -> bytes:
    return zlib.compress(json.dumps(encoded, separators=(",", ":")).encode())


def _unpack(kind, item):
    return decode(kind, _unpack_json(item))


def _unpack_json(item):
    return json.loads(zlib.decompress(item["data"]["B"]))


def _key_text(key: tuple) -> str:
    """A lookup key as a sort key. Keys hold strings, numbers and dates."""
    return json.dumps(
        [k.isoformat() if isinstance(k, date) else k for k in key],
        separators=(",", ":"),
    )
