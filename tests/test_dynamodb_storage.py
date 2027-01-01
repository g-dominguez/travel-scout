"""The DynamoDB adapter at the Storage port seam: what one Storage saves, a
fresh Storage on the same table reads back the same. DynamoDB is moto's
in-process stand-in, so nothing leaves the machine. Data is made up."""

import json
import zlib
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import boto3
import pytest
from moto import mock_aws

from travel_scout.alert_history import CashEmailed
from travel_scout.alerts import AlertedFlight, AlertHistory
from travel_scout.brief import (
    BookingGroup,
    BriefHistory,
    Cabin,
    CardProgram,
    EndReason,
    PointsLimit,
)
from travel_scout.codec import decode, encode
from travel_scout.dynamodb import DynamoDbStorage, create_table
from travel_scout.engine import Engine
from travel_scout.fakes import (
    FakeAwardSource,
    FakeClock,
    FakeMailer,
    FakeModel,
    FakePositioningPrices,
    FakeSpendMeter,
)
from travel_scout.money import Money
from travel_scout.ports import (
    AwardSearch,
    AwardSeat,
    CashFareError,
    CashFareResult,
    CashFlight,
    CashResult,
    CashSearch,
    CashSearchRecord,
    CashSegment,
    Fare,
    FoundSeats,
    Outcome,
    Price,
    SearchPicks,
    SearchRecord,
    Storage,
)
from travel_scout.proposal import CheaperCabin, GroupChoice, Proposal, SeatCount
from travel_scout.transfer_partners import TransferPartner, TransferPartnerList

from briefs import europe_brief, solo_brief

TABLE = "travel-scout-test"
EPOCH = datetime(2000, 1, 1, tzinfo=UTC)


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        client = boto3.client("dynamodb", region_name="us-east-1")
        create_table(client, TABLE)
        yield client


def storage(client) -> DynamoDbStorage:
    """A new Storage each time, so nothing is read from memory."""
    return DynamoDbStorage(table_name=TABLE, client=client)


def test_a_stored_brief_comes_back_with_its_versions_and_approval(client):
    history = BriefHistory(europe_brief())
    history.revise(solo_brief())
    history.approve(1)
    brief_id = storage(client).add_brief(history)

    back = storage(client).brief(brief_id)

    assert back.runnable() == europe_brief()
    assert back.versions == (europe_brief(), solo_brief())
    assert back.ended_because is None


def test_brief_ids_list_every_brief_in_the_order_added_and_saves_replace(client):
    first = storage(client).add_brief(BriefHistory(europe_brief()))
    second = storage(client).add_brief(BriefHistory(solo_brief()))
    ended = storage(client).brief(first)
    ended.end(EndReason.BOOKED)
    storage(client).save_brief(first, ended)

    assert storage(client).brief_ids() == [first, second]
    assert storage(client).brief(first).ended_because is EndReason.BOOKED


def made_up_seat(**changes) -> AwardSeat:
    """Every field filled, so each one is shown to come back."""
    values = dict(
        program="aeroplan",
        origin="NCE",
        destination="LAX",
        departs_on=date(2027, 7, 18),
        cabin=Cabin.PREMIUM_ECONOMY,
        points_per_seat=55_000,
        taxes_per_seat=Money(Decimal("100.25"), "EUR"),
        seats_left=7,
        departs_at="2027-07-18T10:00:00",
        airlines="XX, YY",
        flight_numbers="XX100, YY200",
        stops=1,
        connections=("YUL",),
        mixed_cabin_pct=20,
        last_seen=datetime(2027, 7, 1, 14, 5, tzinfo=UTC),
        booking_link="https://example.com/book",
    )
    return AwardSeat(**(values | changes))


def test_found_seats_come_back_per_search_and_a_save_replaces_only_that_search(
    client,
):
    noon = datetime(2027, 2, 1, 12, tzinfo=UTC)
    nice, paris = made_up_search(), made_up_search(origins="CDG")
    storage(client).save_found_seats(
        "b1", FoundSeats(nice, noon, (made_up_seat(), made_up_seat(stops=0)))
    )
    storage(client).save_found_seats(
        "b1", FoundSeats(paris, noon, (made_up_seat(origin="CDG"),))
    )
    replaced = FoundSeats(
        nice,
        noon + timedelta(hours=1),
        (made_up_seat(taxes_per_seat=None, seats_left=None, last_seen=None),),
    )
    storage(client).save_found_seats("b1", replaced)

    found = storage(client).found_seats("b1")
    assert sorted(found, key=lambda f: f.search.route) == [
        FoundSeats(paris, noon, (made_up_seat(origin="CDG"),)),
        replaced,
    ]
    assert storage(client).found_seats("b2") == []


def test_dropping_one_searchs_seats_keeps_the_others(client):
    noon = datetime(2027, 2, 1, 12, tzinfo=UTC)
    nice, paris = made_up_search(), made_up_search(origins="CDG")
    storage(client).save_found_seats("b1", FoundSeats(nice, noon, (made_up_seat(),)))
    storage(client).save_found_seats("b1", FoundSeats(paris, noon, (made_up_seat(),)))

    storage(client).drop_found_seats("b1", nice)
    storage(client).drop_found_seats("b1", made_up_search(origins="MXP"))  # never saved

    assert storage(client).found_seats("b1") == [
        FoundSeats(paris, noon, (made_up_seat(),))
    ]


def test_a_search_over_several_airports_keeps_and_drops_its_seats(client):
    noon = datetime(2027, 2, 1, 12, tzinfo=UTC)
    hubs = made_up_search(
        origins=frozenset({"NCE", "CDG"}), destinations=frozenset({"LAX", "JFK"})
    )
    found = FoundSeats(hubs, noon, (made_up_seat(origin="CDG", destination="JFK"),))
    storage(client).save_found_seats("b1", found)
    storage(client).record_search(SearchRecord("b1", hubs, noon, Outcome.SEATS, 1))

    assert storage(client).found_seats("b1") == [found]
    assert storage(client).search_records(since=EPOCH)[0].search == hubs
    storage(client).drop_found_seats("b1", hubs)
    assert storage(client).found_seats("b1") == []


def test_seats_saved_before_searches_covered_several_airports_are_read_and_dropped(
    client,
):
    # Stored live with one airport at each end, under "origin" and
    # "destination". Their sort key must stay the same so a drop still finds them.
    old_search = {
        "origin": "NCE",
        "destination": "LAX",
        "first_date": "2027-07-17",
        "last_date": "2027-07-19",
        "cabins": ["economy", "premium economy"],
        "programs": ["aeroplan", "flyingblue"],
    }
    seat = encode(made_up_seat())
    client.put_item(
        TableName=TABLE,
        Item={
            "pk": {"S": "BRIEF#b1"},
            "sk": {"S": "SEATS#" + json.dumps(old_search, separators=(",", ":"), sort_keys=True)},
            "data": {
                "B": zlib.compress(
                    json.dumps(
                        {"search": old_search, "at": "2027-02-01T12:00:00+00:00", "seats": [seat]}
                    ).encode()
                )
            },
        },
    )

    [found] = storage(client).found_seats("b1")
    assert found.search == made_up_search()
    storage(client).drop_found_seats("b1", found.search)
    assert storage(client).found_seats("b1") == []


def made_up_proposal() -> Proposal:
    """Every field filled, including an "or" line, transfers and seat counts."""
    return Proposal(
        origin="NCE",
        destination="LAX",
        departs_on=date(2027, 7, 18),
        choices=(
            GroupChoice(
                booking_group="Ana & Ben",
                cabin=Cabin.PREMIUM_ECONOMY,
                program="aeroplan",
                points_per_seat=55_000,
                taxes_per_seat=Money(Decimal("100.25"), "USD"),
                seats=2,
                cheaper=CheaperCabin(Cabin.ECONOMY, "aeroplan", 30_000),
                transfers=(
                    TransferPartner(CardProgram.AMEX, "aeroplan"),
                    TransferPartner(CardProgram.CAPITAL_ONE, "aeroplan", 4, 3),
                ),
                mixed_cabin_pct=20,
                last_seen=datetime(2027, 7, 1, 14, 5, tzinfo=UTC),
                booking_link="https://example.com/book",
            ),
            GroupChoice(
                booking_group="Eli",
                cabin=Cabin.ECONOMY,
                program="flyingblue",
                points_per_seat=30_000,
                taxes_per_seat=None,
            ),
        ),
        departs_at="2027-07-18T10:00:00",
        flight_numbers="XX100",
        stops=1,
        connections=("YUL",),
        labels=("stretched", "over Cash Limit"),
        cash_limit_status="about $150 over",
        seats=(
            SeatCount(Cabin.PREMIUM_ECONOMY, "aeroplan", left=3, needed=2),
            SeatCount(Cabin.ECONOMY, "flyingblue", left=None, needed=1),
        ),
    )


def test_proposals_come_back_as_saved(client):
    storage(client).save_proposals("b1", [made_up_proposal()])

    assert storage(client).proposals("b1") == [made_up_proposal()]
    assert storage(client).proposals("b2") == []


def test_the_transfer_partner_list_is_none_until_kept_then_comes_back(client):
    assert storage(client).transfer_partners() is None
    partners = TransferPartnerList(
        partners=(
            TransferPartner(CardProgram.CHASE, "flyingblue"),
            TransferPartner(CardProgram.CAPITAL_ONE, "emirates", 4, 3),
        ),
        last_checked=date(2027, 1, 15),
    )

    storage(client).save_transfer_partners(partners)

    assert storage(client).transfer_partners() == partners


def made_up_search(**changes) -> AwardSearch:
    values = dict(
        origins="NCE",
        destinations="LAX",
        first_date=date(2027, 7, 17),
        last_date=date(2027, 7, 19),
        cabins=frozenset({Cabin.PREMIUM_ECONOMY, Cabin.ECONOMY}),
        programs=frozenset({"aeroplan", "flyingblue"}),
    )
    return AwardSearch(**(values | changes))


def test_the_search_record_comes_back_oldest_first_whatever_order_it_was_added(
    client,
):
    noon = datetime(2027, 2, 1, 12, tzinfo=UTC)
    later = SearchRecord("b2", made_up_search(programs=frozenset()), noon, Outcome.FAILED)
    earlier = SearchRecord(
        "b1", made_up_search(), noon - timedelta(minutes=5), Outcome.SEATS, 4
    )
    same_time = SearchRecord("b1", made_up_search(origins="CDG"), noon, Outcome.NO_SEATS)

    for record in (later, earlier, same_time):
        storage(client).record_search(record)

    records = storage(client).search_records(since=EPOCH)
    assert records[0] == earlier
    assert set(records[1:]) == {later, same_time}


def test_a_day_of_searches_comes_back_whole_and_in_order(client):
    noon = datetime(2027, 2, 1, 12, tzinfo=UTC)
    records = [
        SearchRecord(
            "b1",
            made_up_search(origins=f"A{i:02}"),
            noon + timedelta(seconds=i),
            Outcome.NO_SEATS,
        )
        for i in range(60)
    ]
    for record in records:
        storage(client).record_search(record)

    assert storage(client).search_records(since=EPOCH) == records


def test_only_searches_made_since_the_time_asked_come_back(client):
    noon = datetime(2027, 2, 1, 12, tzinfo=UTC)
    midnight = datetime(2027, 2, 1, tzinfo=UTC)
    last_month = SearchRecord("b1", made_up_search(), noon - timedelta(days=30), Outcome.SEATS, 1)
    yesterday = SearchRecord("b1", made_up_search(), midnight - timedelta(microseconds=1), Outcome.NO_SEATS)
    at_midnight = SearchRecord("b1", made_up_search(), midnight, Outcome.NO_SEATS)
    today = SearchRecord("b2", made_up_search(), noon, Outcome.FAILED)
    for record in (last_month, yesterday, at_midnight, today):
        storage(client).record_search(record)

    assert storage(client).search_records(since=midnight) == [at_midnight, today]
    assert storage(client).search_records(since=EPOCH) == [
        last_month, yesterday, at_midnight, today
    ]


def test_one_storage_answers_a_later_and_then_an_earlier_since(client):
    noon = datetime(2027, 2, 1, 12, tzinfo=UTC)
    old = SearchRecord("b1", made_up_search(), noon - timedelta(days=3), Outcome.SEATS, 1)
    new = SearchRecord("b1", made_up_search(), noon, Outcome.NO_SEATS)
    reader = storage(client)
    reader.record_search(old)
    reader.record_search(new)

    assert reader.search_records(since=noon - timedelta(hours=1)) == [new]
    assert reader.search_records(since=noon - timedelta(days=7)) == [old, new]
    assert reader.search_records(since=noon - timedelta(hours=1)) == [new]


def test_a_search_record_expires_once_no_caller_reads_that_far_back(client):
    # DynamoDB's TTL removes it; no query reads back past SEARCH_RECORDS_KEPT.
    from travel_scout.dynamodb import SEARCH_RECORDS_KEPT, TTL_ATTRIBUTE

    noon = datetime(2027, 2, 1, 12, tzinfo=UTC)
    storage(client).record_search(SearchRecord("b1", made_up_search(), noon, Outcome.SEATS, 1))

    [item] = client.scan(TableName=TABLE)["Items"]
    assert int(item[TTL_ATTRIBUTE]["N"]) == int((noon + SEARCH_RECORDS_KEPT).timestamp())


def test_search_picks_are_none_until_saved_then_the_latest_comes_back(client):
    assert storage(client).search_picks("b1") is None
    yesterday = SearchPicks(date(2027, 2, 1), (made_up_search(),))
    today = SearchPicks(
        date(2027, 2, 2),
        (made_up_search(), made_up_search(origins="CDG", programs=frozenset())),
        rejected=("LHR is outside the Reach",),
    )

    storage(client).save_search_picks("b1", yesterday)
    storage(client).save_search_picks("b1", today)

    assert storage(client).search_picks("b1") == today
    assert storage(client).search_picks("b2") is None


def test_search_picks_keep_the_brief_and_programs_they_were_picked_for(client):
    picks = SearchPicks(
        date(2027, 2, 2),
        (made_up_search(),),
        brief=europe_brief(),
        programs=frozenset({"aeroplan", "flyingblue"}),
    )

    storage(client).save_search_picks("b1", picks)

    assert storage(client).search_picks("b1") == picks


def test_search_picks_saved_before_they_kept_their_brief_come_back_without_one(client):
    # Items written before this change hold only day, searches and rejected.
    import zlib

    from travel_scout.codec import encode

    old = {"day": "2027-02-02", "searches": [encode(made_up_search())], "rejected": []}
    client.put_item(
        TableName=TABLE,
        Item={
            "pk": {"S": "BRIEF#b1"},
            "sk": {"S": "SEARCH_PICKS"},
            "data": {"B": zlib.compress(json.dumps(old).encode())},
        },
    )

    picks = storage(client).search_picks("b1")

    assert picks.searches == (made_up_search(),)
    assert (picks.brief, picks.programs) == (None, None)


def test_alert_history_is_empty_until_saved_then_comes_back(client):
    assert storage(client).alert_history("b1") == AlertHistory()
    noon = datetime(2027, 2, 1, 12, tzinfo=UTC)
    history = AlertHistory(
        flights={
            ("NCE", "LAX", date(2027, 7, 18), "XX100", "2027-07-18T10:00:00"): (
                AlertedFlight(
                    110_000,
                    Money(Decimal("200.50"), "USD"),
                    change="price dropped",
                    points_per_seat={"Ana & Ben": 55_000},
                    was_points_per_seat={"Ana & Ben": 60_000},
                )
            ),
            ("CDG", "LAX", date(2027, 7, 17), None, None): AlertedFlight(
                90_000, None, low_on_seats=True, on_the_list=False
            ),
        },
        started=noon,
        last_summary=noon + timedelta(days=7),
        alerts_since_summary=3,
        cash=CashEmailed(on=date(2027, 2, 8), cheapest=Decimal("2850.50"), under_limit=True),
    )

    storage(client).save_alert_history("b1", history)

    assert storage(client).alert_history("b1") == history


def test_the_engine_runs_search_picks_then_searches_then_proposals_on_dynamodb(
    client,
):
    noon = datetime(2027, 2, 1, 12, tzinfo=UTC)
    reply = json.dumps(
        {
            "picks": [
                {
                    "origins": ["NCE"],
                    "destinations": ["LAX"],
                    "dates": [["2027-07-18", "2027-07-18"]],
                    "programs": ["aeroplan"],
                }
            ]
        }
    )
    seat = made_up_seat(
        cabin=Cabin.ECONOMY, points_per_seat=30_000, taxes_per_seat=None
    )

    def engine() -> Engine:
        """A new Engine and Storage for each step, as each Lambda run gets."""
        return Engine(
            award_source=FakeAwardSource([seat]),
            positioning_prices=FakePositioningPrices(),
            model=FakeModel([reply]),
            mailer=FakeMailer(),
            clock=FakeClock(noon),
            storage=storage(client),
            spend_meter=FakeSpendMeter(),
            planner_email="planner@example.com",
            app_url="https://travel-scout.example",
        )

    engine().keep_transfer_partners(
        TransferPartnerList(
            (TransferPartner(CardProgram.AMEX, "aeroplan"),), date(2027, 1, 15)
        )
    )
    brief_id = engine().draft(solo_amex_economy_brief())
    engine().approve(brief_id, version=1)

    engine().pick_searches()
    engine().run_due_searches()
    engine().build_proposals()

    assert engine().todays_searches(brief_id).searches[0].origins == {"NCE"}
    assert [r.outcome for r in engine().search_record(brief_id)] == [Outcome.SEATS]
    [proposal] = engine().proposals(brief_id)
    assert proposal.flight_numbers == "XX100, YY200"
    assert proposal.points == 30_000


def solo_amex_economy_brief():
    """One made-up Traveler, Nice to LAX in economy with Amex points."""
    return replace(
        solo_brief(),
        booking_groups=(
            BookingGroup(
                travelers=("Gus",),
                card_programs=frozenset({CardProgram.AMEX}),
                acceptable_cabins=(Cabin.ECONOMY,),
            ),
        ),
        origin="NCE",
        destination="LAX",
        leave_no_earlier_than=date(2027, 7, 17),
        arrive_by=date(2027, 7, 19),
        points_limits={Cabin.ECONOMY: PointsLimit(35_000)},
    )


def test_build_inputs_are_none_until_saved_then_compare_equal(client):
    partners = TransferPartnerList(
        (TransferPartner(CardProgram.AMEX, "aeroplan"),), date(2027, 1, 15)
    )
    inputs = (europe_brief(), [made_up_seat()], partners)
    assert storage(client).build_inputs("b1") is None

    storage(client).save_build_inputs("b1", inputs)

    assert storage(client).build_inputs("b1") == inputs
    assert storage(client).build_inputs("b1") != (europe_brief(), [], partners)


def test_builds_short_in_a_row_are_0_until_saved_then_come_back(client):
    assert storage(client).builds_short("b1") == 0

    storage(client).save_builds_short("b1", 2)

    assert storage(client).builds_short("b1") == 2


def test_saved_positioning_prices_come_back_with_when_they_were_saved(client):
    noon = datetime(2027, 2, 1, 12, tzinfo=UTC)
    fares_key = ("flight_fares", "JFK", "LAX", "2027-07-18", 6)
    fares = [
        Fare(
            Price(Decimal("1234.50"), "https://example.com/fare"),
            departs_at="2027-07-18T19:30:00",
            arrives_at="2027-07-18T22:45:00",
            flight_numbers="XX300",
        )
    ]
    stay_key = ("stay", "FCO", "2027-07-16", 1, 6)
    train_key = ("train_estimate", "NCE", "FCO")
    train = Price(
        Decimal("80"),
        "https://example.com/a",
        is_estimate=True,
        other_sources=("https://example.com/b",),
    )
    assert storage(client).positioning_price(fares_key) is None

    storage(client).save_positioning_price(fares_key, fares, noon)
    storage(client).save_positioning_price(stay_key, None, noon)
    storage(client).save_positioning_price(train_key, train, noon)

    assert storage(client).positioning_price(fares_key) == (fares, noon)
    assert storage(client).positioning_price(stay_key) == (None, noon)
    assert storage(client).positioning_price(train_key) == (train, noon)



def test_a_saved_connecting_leg_award_lookup_comes_back_as_seats(client):
    noon = datetime(2027, 2, 1, 12, tzinfo=UTC)
    key = ("award_flights", "JFK", "LAX", "2027-07-18", "economy")
    seats = [made_up_seat(origin="JFK", destination="LAX")]

    storage(client).save_positioning_price(key, seats, noon)

    assert storage(client).positioning_price(key) == (seats, noon)


def test_the_adapter_has_every_storage_port_method():
    port = {name for name in vars(Storage) if not name.startswith("_")}

    assert port <= set(dir(DynamoDbStorage))


def test_one_storage_sees_searches_another_recorded_after_its_first_read(client):
    noon = datetime(2027, 2, 1, 12, tzinfo=UTC)
    first = SearchRecord("b1", made_up_search(), noon, Outcome.NO_SEATS)
    second = SearchRecord(
        "b1", made_up_search(), noon + timedelta(minutes=2), Outcome.SEATS, 2
    )
    reader = storage(client)
    reader.record_search(first)
    assert reader.search_records(since=EPOCH) == [first]

    storage(client).record_search(second)

    assert reader.search_records(since=EPOCH) == [first, second]
    assert reader.search_records(since=EPOCH) == [first, second]


def test_a_search_recorded_late_with_an_earlier_time_still_comes_back_in_order(
    client,
):
    # Build Proposals takes the time before its award call and records the
    # search after it returns, while the search job may have recorded since.
    noon = datetime(2027, 2, 1, 12, tzinfo=UTC)
    started_first = SearchRecord("b1", made_up_search(), noon, Outcome.NO_SEATS)
    recorded_first = SearchRecord(
        "b2", made_up_search(), noon + timedelta(seconds=10), Outcome.SEATS, 1
    )
    reader = storage(client)
    reader.record_search(recorded_first)
    assert reader.search_records(since=EPOCH) == [recorded_first]

    storage(client).record_search(started_first)

    assert reader.search_records(since=EPOCH) == [started_first, recorded_first]


def made_up_thread():
    from travel_scout.chat import (
        Ask,
        BriefCard,
        BriefDraft,
        CardRow,
        GroupDraft,
        Message,
        MessageKind,
        Thread,
    )
    from travel_scout.brief import Reach

    at = datetime(2027, 2, 1, 12, tzinfo=UTC)
    draft = BriefDraft(
        booking_groups=(
            GroupDraft(("Ana", "Ben"), frozenset({CardProgram.CHASE}), (Cabin.PREMIUM_ECONOMY, Cabin.ECONOMY)),
            GroupDraft(("Cleo",)),
        ),
        origin="NCE",
        leave_no_earlier_than=date(2027, 7, 17),
        points_limits={Cabin.PREMIUM_ECONOMY: 60_000},
        points_stretches={Cabin.PREMIUM_ECONOMY: 10_000},
        cash_limit_usd=2_500,
        origin_reach=Reach("European hubs", frozenset({"CDG", "FCO"})),
        preferences=("no red-eyes",),
    )
    return Thread(
        owner_id="planner-1",
        messages=(
            Message(MessageKind.PLANNER, "six of us", at),
            Message(MessageKind.QUESTION, "Who?", at, asks=(Ask("card_programs", "Cleo", "some cards"),)),
            Message(MessageKind.BRIEF_CARD, "Here", at, card=BriefCard(1, (CardRow("From", "NCE"),))),
            Message(MessageKind.NOT_APPROVED, "No", at, version=1, reasons=("No Cash Limit",)),
        ),
        draft=draft,
        card_version=1,
    )


def test_a_thread_comes_back_whole_and_its_brief_lives_under_the_same_id(client):
    thread = made_up_thread()
    first = storage(client).add_thread(thread)
    second = storage(client).add_thread(thread)
    storage(client).save_brief(first, BriefHistory(europe_brief()))

    assert storage(client).thread(first) == thread
    assert storage(client).thread_ids() == [first, second]
    assert storage(client).brief_ids() == [first]
    with pytest.raises(KeyError):
        storage(client).thread("no-such-thread")


def test_stretch_questions_come_back_by_number_and_a_save_replaces_one(client):
    from travel_scout.chat import StretchAnswer, StretchQuestion

    at = datetime(2027, 2, 1, 12, tzinfo=UTC)

    def question(number: int, **changes) -> StretchQuestion:
        values = dict(
            number=number,
            cabin=Cabin.BUSINESS,
            points_per_seat=95_000,
            limit_points=90_000,
            limit_stretch=0,
            flight="XX200: BOS to HND",
            asked_at=at,
            thread_position=3,
        )
        return StretchQuestion(**(values | changes))

    assert storage(client).stretch_questions("brief-1") == []
    for number in (2, 1, 10):
        storage(client).save_stretch_question("brief-1", question(number))
    answered = question(1, answer=StretchAnswer.NO, answered_at=at)
    storage(client).save_stretch_question("brief-1", answered)

    assert storage(client).stretch_questions("brief-1") == [
        answered,
        question(2),
        question(10),
    ]
    assert storage(client).stretch_questions("brief-2") == []


def test_a_cash_brief_comes_back_as_a_cash_brief_beside_award_versions(client):
    from briefs import cash_brief

    history = BriefHistory(cash_brief())
    history.revise(replace(cash_brief(), every_other_day=True, max_stops=1, airlines=("ONEWORLD",)))
    history.approve(2)
    brief_id = storage(client).add_brief(history)
    award = storage(client).add_brief(BriefHistory(solo_brief()))

    back = storage(client).brief(brief_id)

    assert back.versions == history.versions
    assert back.approved_version == 2
    assert storage(client).brief(award).versions == (solo_brief(),)


def test_a_cash_thread_comes_back_with_its_kind_and_draft(client):
    from travel_scout.brief import CashPlace, Party
    from travel_scout.cash_chat import CashDraft
    from travel_scout.chat import BriefKind

    thread = replace(
        made_up_thread(),
        kind=BriefKind.CASH,
        cash=CashDraft(
            origin=CashPlace(airports=("DEN", "COS")),
            destination=CashPlace(city_code="/m/04jpl", name="London", city_airports=("LHR",)),
            party=Party(adults=2, infants_on_lap=1),
            acceptable_cabins=(Cabin.ECONOMY,),
            avoid_connections=("ORD",),
            place_words={"origin": "Denver area"},
        ),
    )
    thread_id = storage(client).add_thread(thread)

    assert storage(client).thread(thread_id) == thread


def test_a_thread_stored_before_cash_briefs_reads_as_an_award_thread(client):
    from travel_scout.chat import BriefKind

    thread_id = storage(client).add_thread(made_up_thread())
    item = client.get_item(
        TableName=TABLE, Key={"pk": {"S": "THREAD"}, "sk": {"S": thread_id}}
    )["Item"]
    data = json.loads(zlib.decompress(item["data"]["B"]))
    del data["kind"], data["cash"]
    client.put_item(
        TableName=TABLE,
        Item={**item, "data": {"B": zlib.compress(json.dumps(data).encode())}},
    )

    back = storage(client).thread(thread_id)

    assert back.kind is None
    assert back.brief_kind == BriefKind.AWARD


def made_up_cash_search(day: int = 4, cabin: Cabin = Cabin.ECONOMY) -> CashSearch:
    return CashSearch("DEN", "/m/04jpl", date(2027, 5, day), cabin)


def test_cash_search_tries_come_back_oldest_first_from_the_time_asked(client):
    noon = datetime(2027, 5, 4, 12, tzinfo=UTC)
    tries = [
        CashSearchRecord("b1", made_up_cash_search(), noon, failure=CashFareError.BLOCKED),
        CashSearchRecord("b2", made_up_cash_search(5, Cabin.PREMIUM_ECONOMY), noon - timedelta(hours=1)),
        CashSearchRecord("b1", made_up_cash_search(), noon + timedelta(minutes=30)),
        CashSearchRecord("b1", made_up_cash_search(6), noon - timedelta(days=1)),
    ]
    for record in tries:
        storage(client).record_cash_search(record)

    assert storage(client).cash_search_records(since=noon - timedelta(hours=1)) == [
        tries[1],
        tries[0],
        tries[2],
    ]


def test_a_cash_search_try_expires_after_30_days(client):
    from travel_scout.dynamodb import TTL_ATTRIBUTE

    noon = datetime(2027, 5, 4, 12, tzinfo=UTC)
    storage(client).record_cash_search(CashSearchRecord("b1", made_up_cash_search(), noon))

    [item] = client.scan(TableName=TABLE)["Items"]
    assert int(item[TTL_ATTRIBUTE]["N"]) == int((noon + timedelta(days=30)).timestamp())


def test_every_good_cash_result_is_kept_per_brief_oldest_seen_first(client):
    seen = datetime(2027, 5, 4, 8, tzinfo=UTC)
    flight = CashFlight(
        price=Decimal("1234.50"),
        currency="USD",
        stops=1,
        duration_minutes=655,
        segments=(
            CashSegment("ZZ", "ZZ101", "DEN", "XXA", "2027-05-04T09:00:00", "2027-05-04T15:00:00", "economy"),
            CashSegment("ZZ", "ZZ202", "XXA", "LHR", "2027-05-04T17:00:00", "2027-05-05T07:55:00", "economy"),
        ),
        cabin_matches=True,
    )
    first = CashResult(
        made_up_cash_search(),
        seen,
        CashFareResult(
            flights=(flight,),
            price_level="typical",
            lowest_price=Decimal("1100"),
            search_url="https://www.google.com/travel/flights?tfs=made-up",
            credits=5,
        ),
    )
    later = replace(first, seen_at=seen + timedelta(days=1))
    other = replace(first, search=made_up_cash_search(5))
    for result in (later, first, other):
        storage(client).save_cash_result("b1", result)
    storage(client).save_cash_result("b2", first)

    assert storage(client).cash_results("b1") == [first, other, later]
    assert storage(client).cash_results("b3") == []


def test_a_cash_notice_is_added_once(client):
    assert storage(client).add_cash_notice("b1", "allowance 2027-05-04") is True
    assert storage(client).add_cash_notice("b1", "allowance 2027-05-04") is False
    assert storage(client).add_cash_notice("b2", "allowance 2027-05-04") is True
    assert storage(client).add_cash_notice("b1", "allowance 2027-05-05") is True


def test_a_paused_brief_comes_back_paused(client):
    history = BriefHistory(europe_brief())
    history.approve(1)
    history.pause()
    brief_id = storage(client).add_brief(history)

    back = storage(client).brief(brief_id)

    assert (back.paused, back.ended_because, back.runnable()) == (True, None, None)


def test_a_brief_stopped_before_pause_existed_comes_back_paused_and_resumable():
    # Before #87, Stop stored "stopped" as the reason the Brief ended.
    stored = {
        "versions": [encode(europe_brief())],
        "approved_version": 1,
        "ended_because": "stopped",
    }

    history = decode(BriefHistory, stored)

    assert (history.paused, history.ended_because) == (True, None)
    history.resume()
    assert history.runnable() == europe_brief()
    assert encode(history)["ended_because"] is None
    history.pause()
    assert encode(history) == stored
