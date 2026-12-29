"""The rest of the thread at the Engine seam: Proposals shown in the thread,
seats rechecked when one is opened, Stretch questions, and Booked and Stop.
The chat Lambda and the scheduled jobs call the Engine the same way. Every
seat here is made up; no email is sent."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from travel_scout.brief import Cabin, CardProgram
from travel_scout.chat import MessageKind
from travel_scout.engine import Engine
from travel_scout.fakes import (
    FakeAwardSource,
    FakeClock,
    FakeMailer,
    FakeModel,
    FakePositioningPrices,
    FakeSpendMeter,
    InMemoryStorage,
)
from travel_scout.money import Money
from travel_scout.ports import AwardSeat, Outcome
from travel_scout.transfer_partners import TransferPartner, TransferPartnerList

from test_chat import SOLO_PROMPT, extracted, solo_replies

NOW = datetime(2027, 2, 1, 12, tzinfo=timezone.utc)
PLANNER = "planner@example.com"
APP = "https://travel-scout.example"
J = Cabin.BUSINESS


def made_up_seat(**changes) -> AwardSeat:
    """Fits the chat's solo Brief: Boston to Tokyo in business, within its
    90,000-point limit, on flight XX200."""
    values = dict(
        program="aeroplan",
        origin="BOS",
        destination="HND",
        departs_on=date(2027, 3, 5),
        cabin=J,
        points_per_seat=85_000,
        taxes_per_seat=Money(Decimal("56.10"), "USD"),
        seats_left=4,
        departs_at="2027-03-05T11:05:00",
        arrives_at="2027-03-06T15:20:00",
        flight_numbers="XX200",
        last_seen=datetime(2027, 1, 31, 14, 5, tzinfo=timezone.utc),
        booking_link="https://example.test/aeroplan",
    )
    return AwardSeat(**(values | changes))


class World:
    """One running solo Brief, written and approved in the chat."""

    def __init__(self, seats=(made_up_seat(),), replies=(), clock=None) -> None:
        self.clock = clock or FakeClock(NOW)
        self.mailer = FakeMailer()
        self.award_source = FakeAwardSource(list(seats))
        self.model = FakeModel(solo_replies() + list(replies))
        self.storage = InMemoryStorage()
        self.spend = FakeSpendMeter()
        self.engine = Engine(
            award_source=self.award_source,
            positioning_prices=FakePositioningPrices(),
            model=self.model,
            mailer=self.mailer,
            clock=self.clock,
            storage=self.storage,
            spend_meter=self.spend,
            planner_email=PLANNER,
            app_url=APP,
            # Rounds here stand for later runs; when an identical search
            # may repeat is tested in test_search_runner and test_search_picks.
            repeat_interval=timedelta(0),
        )
        self.engine.keep_transfer_partners(
            TransferPartnerList(
                partners=(TransferPartner(CardProgram.CHASE, "aeroplan"),),
                last_checked=NOW.date(),
            )
        )
        self.thread_id = self.engine.start_thread(owner_id="planner-1", prompt=SOLO_PROMPT)
        self.engine.approve_thread(self.thread_id, version=1)

    def a_round(self) -> None:
        self.engine.run_due_searches()
        self.engine.build_proposals()

    def thread(self):
        return self.engine.thread(self.thread_id)


def test_the_thread_shows_each_proposal_with_all_its_details():
    world = World()
    world.a_round()

    [proposal] = world.thread().proposals

    assert proposal.proposal_id
    assert proposal.flight == (
        "XX200: BOS to HND, leaves Fri 5 Mar 2027 at 11:05 local, nonstop"
    )
    assert proposal.arrives == "arrives 6 Mar 2027 at 15:20 local"
    assert proposal.labels == ()
    assert proposal.price == "85,000 points and $56 cash for everyone"
    assert proposal.cash_limit_status == "about $340 under"
    [group] = proposal.groups
    assert group.booking_group == "Gus"
    assert group.line == "1 seat: business on aeroplan, 85,000 points per seat"
    assert group.details == (
        "Transfer from: Chase to aeroplan, 1:1",
        "Last Seen 31 Jan 2027 14:05 UTC",
    )
    assert proposal.seats == ("business, aeroplan: 4 left, need 1",)
    assert proposal.cash_lines == ("Award taxes and fees: $56",)
    assert proposal.booking_links == (("aeroplan", "https://example.test/aeroplan"),)
    assert proposal.warning.startswith("Confirm the seats with the airline")
    assert proposal.copy_for_the_group.startswith(proposal.flight)


def opened_after_a_round(world: World):
    world.a_round()
    [listed] = world.thread().proposals
    return listed, world.engine.open_proposal(world.thread_id, listed.proposal_id)


def test_opening_a_proposal_rechecks_its_seats_within_the_briefs_share_and_records_the_call():
    world = World()
    world.a_round()
    world.award_source.seats_back([made_up_seat(seats_left=3)])
    [listed] = world.thread().proposals
    used_before = world.thread().calls_used_today

    opened = world.engine.open_proposal(world.thread_id, listed.proposal_id)

    recheck = world.award_source.searches[-1]
    assert recheck.route == "BOS to HND"
    assert recheck.first_date == recheck.last_date == date(2027, 3, 5)
    assert world.engine.search_record(world.thread_id)[-1].outcome == Outcome.SEATS
    assert world.thread().calls_used_today == used_before + 1
    assert opened.rechecked is True
    assert opened.note == "Seats rechecked just now, using 1 of this Brief's calls today."
    assert opened.proposal.seats == ("business, aeroplan: 3 left, need 1",)


def test_without_calls_left_in_the_share_opening_shows_the_last_seen_seats_and_says_why():
    world = World()
    world.a_round()
    world.award_source.seats_back([made_up_seat(seats_left=2)])
    for _ in range(599):
        world.engine.run_due_searches()
    assert world.thread().calls_used_today == 600
    [listed] = world.thread().proposals
    searches_before = len(world.award_source.searches)

    opened = world.engine.open_proposal(world.thread_id, listed.proposal_id)

    assert len(world.award_source.searches) == searches_before
    assert opened.rechecked is False
    assert opened.note == (
        "Not rechecked: this Brief has used all 600 of its calls today. "
        "These are the seats last seen."
    )
    assert opened.proposal == listed


def test_a_failed_recheck_shows_the_last_seen_seats_and_is_recorded_as_failed():
    world = World()
    world.a_round()
    world.award_source.failing = True
    [listed] = world.thread().proposals

    opened = world.engine.open_proposal(world.thread_id, listed.proposal_id)

    assert world.engine.search_record(world.thread_id)[-1].outcome == Outcome.FAILED
    assert opened.rechecked is False
    assert opened.note == (
        "The recheck call failed, which says nothing about availability. "
        "These are the seats last seen."
    )
    assert opened.proposal == listed


def test_a_recheck_that_finds_the_seats_gone_says_so():
    world = World()
    world.a_round()
    world.award_source.seats_gone()
    [listed] = world.thread().proposals

    opened = world.engine.open_proposal(world.thread_id, listed.proposal_id)

    assert world.engine.search_record(world.thread_id)[-1].outcome == Outcome.NO_SEATS
    assert opened.rechecked is True
    assert opened.note == (
        "Seats rechecked just now: this flight no longer has seats for every "
        "Booking Group within the Brief. These are the seats last seen."
    )
    assert opened.proposal == listed


def test_opening_the_same_proposal_again_within_10_minutes_spends_no_call():
    world = World()
    listed, _ = opened_after_a_round(world)
    world.clock.advance(timedelta(minutes=9))
    searches_before = len(world.award_source.searches)

    opened = world.engine.open_proposal(world.thread_id, listed.proposal_id)

    assert len(world.award_source.searches) == searches_before
    assert opened.note == "Seats rechecked 9 minutes ago."

    world.clock.advance(timedelta(minutes=1))
    world.engine.open_proposal(world.thread_id, listed.proposal_id)
    assert len(world.award_source.searches) == searches_before + 1


class TickingClock(FakeClock):
    """Moves on a millisecond every time it is read, as a real clock does."""

    def now(self) -> datetime:
        self.advance(timedelta(milliseconds=1))
        return super().now()


def test_opening_again_within_10_minutes_shows_the_seats_the_recheck_found_with_a_real_clock():
    world = World(clock=TickingClock(NOW))
    world.a_round()
    world.award_source.seats_back([made_up_seat(seats_left=3)])
    [listed] = world.thread().proposals
    world.engine.open_proposal(world.thread_id, listed.proposal_id)
    world.clock.advance(timedelta(minutes=2))
    searches_before = len(world.award_source.searches)

    opened = world.engine.open_proposal(world.thread_id, listed.proposal_id)

    assert len(world.award_source.searches) == searches_before
    assert opened.note == "Seats rechecked 2 minutes ago."
    assert opened.proposal.seats == ("business, aeroplan: 3 left, need 1",)


def test_opening_a_proposal_of_an_ended_brief_spends_no_call():
    world = World()
    world.a_round()
    [listed] = world.thread().proposals
    world.engine.stop(world.thread_id)
    searches_before = len(world.award_source.searches)

    opened = world.engine.open_proposal(world.thread_id, listed.proposal_id)

    assert len(world.award_source.searches) == searches_before
    assert opened.note == "Not rechecked: this Brief has ended. These are the seats last seen."


# --- Stretch questions --------------------------------------------------------
#
# The rule code follows: after a build leaves a Brief with no Proposals, if
# some found flight would make one were a single cabin's Points Limit to bend
# past its Stretch, Travel Scout asks to go up to the fewest points per seat
# that would do it. One unanswered question per Brief at a time, and after a
# "no" it never asks that cabin at that many points or more again.


def stretch_questions(world: World):
    return [m for m in world.thread().messages if m.kind == MessageKind.STRETCH_QUESTION]


def test_with_no_proposal_inside_the_limits_it_asks_to_go_past_the_stretch_in_the_thread():
    # The solo Brief's business Points Limit is 90,000 with no Stretch.
    world = World(seats=[made_up_seat(points_per_seat=95_000)])

    world.a_round()

    assert world.thread().proposals == ()
    [question] = stretch_questions(world)
    assert question.stretch.number == 1
    assert (question.stretch.cabin, question.stretch.points_per_seat) == (J, 95_000)
    assert question.stretch.answer is None
    assert question.text == (
        "No Proposal fits the Brief yet. XX200: BOS to HND, leaves Fri 5 Mar 2027 "
        "at 11:05 local, nonstop would fit if business went up to 95,000 points "
        "per seat. Its Points Limit is 90,000 with no Stretch. May I go up to "
        "95,000? Until you answer, I keep searching within the current limits."
    )


def test_the_question_is_emailed_once_with_a_link_to_it_in_the_thread():
    world = World(seats=[made_up_seat(points_per_seat=95_000)])
    world.a_round()

    assert world.engine.send_alerts() == {world.thread_id: 1}
    [email] = world.mailer.sent
    assert email.to == PLANNER
    assert email.subject == "Travel Scout question: BOS to HND"
    assert "May I go up to 95,000?" in email.body
    assert f"{APP}/briefs/{world.thread_id}#stretch-1" in email.body

    assert world.engine.send_alerts() == {world.thread_id: 0}


def test_it_keeps_searching_within_the_current_limits_while_it_waits():
    world = World(seats=[made_up_seat(points_per_seat=95_000)])
    world.a_round()
    searches_before = len(world.award_source.searches)

    world.award_source.seats_back(
        [made_up_seat(points_per_seat=95_000), made_up_seat(flight_numbers="XX300", points_per_seat=88_000)]
    )
    world.a_round()

    assert len(world.award_source.searches) == searches_before + 1
    [proposal] = world.thread().proposals
    assert proposal.flight.startswith("XX300")
    assert proposal.labels == ()
    assert len(stretch_questions(world)) == 1


def test_only_one_question_waits_at_a_time():
    world = World(seats=[made_up_seat(points_per_seat=95_000)])
    world.a_round()

    world.award_source.seats_back([made_up_seat(points_per_seat=92_000)])
    world.a_round()

    assert len(stretch_questions(world)) == 1


def test_no_question_while_some_proposal_fits_inside_the_limits():
    world = World(
        seats=[made_up_seat(), made_up_seat(flight_numbers="XX300", points_per_seat=95_000)]
    )

    world.a_round()

    assert len(world.thread().proposals) == 1
    assert stretch_questions(world) == []


def test_yes_is_recorded_and_runs_a_new_version_with_the_stretch_so_the_flight_is_proposed_as_stretched():
    world = World(seats=[made_up_seat(points_per_seat=95_000)])
    world.a_round()

    world.engine.answer_stretch(world.thread_id, number=1, yes=True)

    thread = world.thread()
    [question] = stretch_questions(world)
    assert question.stretch.answer.value == "yes"
    planner, reply = thread.messages[-2:]
    assert planner.kind == MessageKind.PLANNER
    assert planner.text == "Yes, go up to 95,000 points per seat in business."
    assert reply.kind == MessageKind.APPROVED
    assert reply.text == (
        "Version 2 approved: business may now go up to 95,000 points per seat "
        "(Points Limit 90,000, Stretch 5,000). Proposals past the Points Limit "
        "are labeled stretched."
    )
    assert thread.approved_version == 2
    limit = world.engine.running_brief(world.thread_id).points_limits[J]
    assert (limit.points, limit.stretch) == (90_000, 5_000)

    world.a_round()

    [proposal] = world.thread().proposals
    assert proposal.labels == ("stretched",)


def test_no_is_recorded_and_that_cabin_is_never_asked_about_at_that_price_or_more_again():
    world = World(seats=[made_up_seat(points_per_seat=95_000)])
    world.a_round()

    world.engine.answer_stretch(world.thread_id, number=1, yes=False)

    [question] = stretch_questions(world)
    assert question.stretch.answer.value == "no"
    assert world.thread().messages[-1].text == (
        "Noted. I'll keep searching within the current limits and won't ask "
        "about business at 95,000 points or more again."
    )
    assert world.engine.running_brief(world.thread_id).points_limits[J].stretch == 0

    world.award_source.seats_back([made_up_seat(points_per_seat=97_000)])
    world.a_round()
    assert len(stretch_questions(world)) == 1

    world.award_source.seats_back([made_up_seat(points_per_seat=93_000)])
    world.a_round()
    assert [q.stretch.points_per_seat for q in stretch_questions(world)] == [95_000, 93_000]


def test_yes_while_a_newer_card_waits_is_refused_until_that_card_is_approved():
    cash_500 = extracted({"field": "cash_limit", "value": 500, "quote": "$500"})
    world = World(seats=[made_up_seat(points_per_seat=95_000)], replies=[cash_500])
    world.a_round()
    world.engine.say(world.thread_id, "Make the cash limit $500")

    world.engine.answer_stretch(world.thread_id, number=1, yes=True)

    thread = world.thread()
    assert (thread.approved_version, thread.pending_version) == (1, 2)
    assert world.engine.running_brief(world.thread_id).points_limits[J].stretch == 0
    [question] = stretch_questions(world)
    assert question.stretch.answer is None
    assert thread.messages[-1].kind == MessageKind.NOTE
    assert thread.messages[-1].text == (
        "Version 2 is waiting for your approval, so I can't add the Stretch yet. "
        "Approve version 2 or tell me what to change, then answer this question again."
    )

    world.engine.approve_thread(world.thread_id, version=2)
    world.engine.answer_stretch(world.thread_id, number=1, yes=True)

    running = world.engine.running_brief(world.thread_id)
    assert running.cash_limit.usd == 500
    assert running.points_limits[J].stretch == 5_000
    assert world.thread().approved_version == 3


def test_a_question_can_be_answered_only_once():
    world = World(seats=[made_up_seat(points_per_seat=95_000)])
    world.a_round()
    world.engine.answer_stretch(world.thread_id, number=1, yes=False)

    world.engine.answer_stretch(world.thread_id, number=1, yes=True)

    assert world.engine.running_brief(world.thread_id).points_limits[J].stretch == 0
    assert world.thread().messages[-1].text == "That question was already answered (no)."


# --- Booked and Stop ----------------------------------------------------------


def test_booked_ends_the_brief_and_says_so_in_the_thread():
    world = World()
    world.a_round()

    world.engine.booked_thread(world.thread_id)

    thread = world.thread()
    assert thread.status.value == "ended"
    assert thread.ended_because == "booked"
    assert thread.messages[-1].kind == MessageKind.ENDED
    assert thread.messages[-1].text == (
        "Booked. This Brief has ended: no more searches, Proposals or alerts."
    )
    searches_before = len(world.award_source.searches)
    world.a_round()
    assert len(world.award_source.searches) == searches_before


def test_stop_ends_the_brief_and_says_so_in_the_thread():
    world = World()

    world.engine.stop_thread(world.thread_id)

    thread = world.thread()
    assert thread.ended_because == "stopped"
    assert thread.messages[-1].text == (
        "Stopped. This Brief has ended: no more searches, Proposals or alerts."
    )
    assert world.engine.running_brief_ids() == []


def test_a_brief_that_has_ended_keeps_its_first_reason():
    world = World()
    world.engine.stop_thread(world.thread_id)

    world.engine.booked_thread(world.thread_id)

    thread = world.thread()
    assert thread.ended_because == "stopped"
    assert thread.messages[-1].kind == MessageKind.NOTE
    assert thread.messages[-1].text == "This Brief has already ended (stopped)."


def test_a_thread_with_no_brief_card_yet_has_nothing_to_end():
    from test_chat import extracted

    engine = World(replies=[extracted(), "Who's flying?"]).engine
    thread_id = engine.start_thread(owner_id="planner-1", prompt="Help me get home")

    engine.stop_thread(thread_id)

    assert engine.thread(thread_id).messages[-1].text == (
        "There's no Brief to end yet. Nothing runs until a Brief is approved."
    )


# --- The spend cap in the chat --------------------------------------------------


AT_CAP_NOTE = (
    "This month's spend has reached the $25.00 cap, so I can't read new "
    "messages until next month. Approve, Booked, Stop and Stretch answers "
    "still work, and award searches keep running."
)


def test_at_the_cap_a_message_is_kept_but_not_read_by_the_model():
    world = World()
    world.spend.spent_usd = Decimal(25)
    prompts = len(world.model.prompts)

    world.engine.say(world.thread_id, "Make the cash limit $500")

    assert len(world.model.prompts) == prompts
    planner, note = world.thread().messages[-2:]
    assert planner.text == "Make the cash limit $500"
    assert note.kind == MessageKind.NOTE
    assert note.text == AT_CAP_NOTE
    assert world.thread().pending_version is None


def test_at_the_cap_a_new_thread_is_kept_but_not_read_by_the_model():
    world = World()
    world.spend.spent_usd = Decimal(30)
    prompts = len(world.model.prompts)

    thread_id = world.engine.start_thread(owner_id="planner-1", prompt=SOLO_PROMPT)

    assert len(world.model.prompts) == prompts
    assert world.engine.thread(thread_id).messages[-1].text == AT_CAP_NOTE


def test_when_the_spend_cant_be_read_a_message_is_not_read_by_the_model():
    world = World()
    world.spend.failing = True
    prompts = len(world.model.prompts)

    world.engine.say(world.thread_id, "Make the cash limit $500")

    assert len(world.model.prompts) == prompts
    assert world.thread().messages[-1].text == (
        "This month's spend couldn't be read, so I can't read new messages "
        "until it can. Approve, Booked, Stop and Stretch answers still work, "
        "and award searches keep running."
    )


def test_at_the_cap_approve_stretch_answers_and_booked_still_work():
    world = World(seats=[made_up_seat(points_per_seat=95_000)])
    world.a_round()
    world.spend.spent_usd = Decimal(25)
    prompts = len(world.model.prompts)

    world.engine.answer_stretch(world.thread_id, number=1, yes=True)
    assert world.thread().approved_version == 2
    world.engine.booked_thread(world.thread_id)

    assert world.thread().ended_because == "booked"
    assert len(world.model.prompts) == prompts


def test_at_the_cap_a_card_can_still_be_approved():
    cash_500 = extracted({"field": "cash_limit", "value": 500, "quote": "$500"})
    world = World(replies=[cash_500])
    world.engine.say(world.thread_id, "Make the cash limit $500")
    world.spend.spent_usd = Decimal(25)

    world.engine.approve_thread(world.thread_id, version=2)

    assert world.thread().approved_version == 2


def test_an_alert_email_also_says_in_the_thread_how_many_proposals_are_new():
    world = World()
    world.a_round()

    world.engine.send_alerts()

    last = world.thread().messages[-1]
    assert last.kind == MessageKind.PROPOSALS
    assert last.text == "1 new Proposal."


def test_the_thread_message_counts_each_kind_of_change_the_email_named():
    world = World()
    world.a_round()
    world.engine.send_alerts()

    world.award_source.seats_back(
        [
            made_up_seat(points_per_seat=80_000),
            made_up_seat(flight_numbers="XX300", points_per_seat=88_000),
        ]
    )
    world.a_round()
    world.engine.send_alerts()

    last = world.thread().messages[-1]
    assert last.kind == MessageKind.PROPOSALS
    assert last.text == "1 new Proposal and 1 price drop."


def test_no_alert_email_means_no_new_thread_message():
    world = World()
    world.a_round()
    world.engine.send_alerts()
    count = len(world.thread().messages)

    world.engine.send_alerts()

    assert len(world.thread().messages) == count
