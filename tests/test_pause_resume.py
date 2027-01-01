"""Pause and Resume (#87): Pause turns a Brief off until the Planner resumes
it; only Booked and "arrive by" passing end a Brief for good."""

from datetime import timedelta

from test_chat_proposals import World

from travel_scout.chat import MessageKind
from travel_scout.fakes import FakeSchedules


def test_pause_turns_the_brief_off_and_says_so_in_the_thread():
    world = World()

    world.engine.pause_thread(world.thread_id)

    thread = world.thread()
    assert thread.status.value == "paused"
    assert thread.ended_because is None
    assert thread.messages[-1].kind == MessageKind.PAUSED
    assert thread.messages[-1].text == (
        "Paused. This Brief won't search, build Proposals or send alerts until "
        "you resume it. You can still change it here."
    )
    assert world.engine.running_brief_ids() == []
    searches_before = len(world.award_source.searches)
    world.a_round()
    assert len(world.award_source.searches) == searches_before


def test_pausing_a_paused_or_ended_brief_changes_nothing_and_says_why():
    paused, booked = World(), World()
    paused.engine.pause_thread(paused.thread_id)
    booked.engine.booked_thread(booked.thread_id)

    paused.engine.pause_thread(paused.thread_id)
    booked.engine.pause_thread(booked.thread_id)

    assert paused.thread().messages[-1].text == "This Brief is already paused."
    assert booked.thread().messages[-1].text == "This Brief has ended (booked)."
    assert booked.thread().status.value == "ended"


def test_a_thread_with_no_brief_card_yet_has_nothing_to_pause():
    from test_chat import extracted

    engine = World(replies=[extracted(), "Who's flying?"]).engine
    thread_id = engine.start_thread(owner_id="planner-1", prompt="Help me get home")

    engine.pause_thread(thread_id)

    assert engine.thread(thread_id).messages[-1].text == (
        "There's no Brief to pause yet. Nothing runs until a Brief is approved."
    )


def test_resume_turns_a_paused_brief_back_on_and_the_busy_jobs_with_it():
    schedules = FakeSchedules()
    world = World(schedules=schedules)
    world.engine.pause_thread(world.thread_id)
    schedules.on = False  # as the 00:05 check leaves them with nothing running

    world.engine.resume_thread(world.thread_id)

    thread = world.thread()
    assert thread.status.value == "running"
    assert thread.messages[-1].kind == MessageKind.RESUMED
    assert thread.messages[-1].text == (
        "Resumed. Searches start on the next run, within this Brief's share "
        "of 600 calls a day."
    )
    assert schedules.on is True
    searches_before = len(world.award_source.searches)
    world.a_round()
    assert len(world.award_source.searches) > searches_before


def test_resume_is_refused_once_arrive_by_has_passed():
    world = World()  # arrives by 2027-03-06, no Stretch
    world.engine.pause_thread(world.thread_id)
    world.clock.advance(timedelta(days=34))  # 2027-03-07, before the 00:05 check

    world.engine.resume_thread(world.thread_id)

    thread = world.thread()
    assert thread.status.value == "paused"
    refused = thread.messages[-1]
    assert refused.kind == MessageKind.NOT_RESUMED
    assert refused.text == "This Brief can't resume."
    assert refused.reasons == ('"Arrive by" has passed (the last day was 2027-03-06).',)
    assert world.engine.running_brief_ids() == []


def test_resuming_a_cash_brief_is_refused_when_the_allowance_has_no_room():
    from test_cash_chat import CASH_PROMPT, CASH_VALUES, make_engine, reply

    from travel_scout.fakes import FakeModel

    wide = [dict(v) for v in CASH_VALUES]
    wide[3] = {"field": "arrive_by", "value": "2027-06-10", "quote": "there by June 10"}
    engine = make_engine(FakeModel([reply("cash", *CASH_VALUES), reply("cash", *wide)]))
    paused = engine.start_thread(owner_id="planner-1", prompt=CASH_PROMPT)
    engine.approve_thread(paused, 1)  # 30 credits a day
    engine.pause_thread(paused)
    other = engine.start_thread(owner_id="planner-1", prompt=CASH_PROMPT.replace("May 6", "June 10"))
    engine.approve_thread(other, 1)  # 380 of the 400, with the paused one taking none

    engine.resume_thread(paused)

    refused = engine.thread(paused).messages[-1]
    assert refused.kind == MessageKind.NOT_RESUMED
    assert refused.reasons == (
        "This Brief needs 30 credits a day (6 searches: 3 departure dates "
        "x 2 cabins x 1 route, 5 credits each). Cash Briefs share 400 credits "
        "a day and the other running Cash Briefs use 380, leaving 20.",
        "To fit, narrow the window to 2 departure dates: 20 credits a day.",
        "To fit, drop premium economy: 15 credits a day.",
        "To fit, search every other day: 20 credits a day.",
    )
    assert engine.running_brief_ids() == [other]


def test_resuming_a_brief_that_isnt_paused_changes_nothing_and_says_why():
    running, booked = World(), World()
    booked.engine.booked_thread(booked.thread_id)

    running.engine.resume_thread(running.thread_id)
    booked.engine.resume_thread(booked.thread_id)

    assert running.thread().messages[-1].text == "This Brief isn't paused."
    assert booked.thread().messages[-1].text == "This Brief has ended (booked)."
    assert booked.thread().status.value == "ended"


def test_a_paused_brief_can_be_changed_and_approving_the_change_resumes_it():
    from test_chat import extracted

    world = World(replies=[extracted({"field": "cash_limit", "value": 500, "quote": "$500"})])
    world.engine.pause_thread(world.thread_id)

    world.engine.say(world.thread_id, "Make the cash limit $500")

    thread = world.thread()
    assert thread.messages[-1].card.version == 2
    assert (thread.status.value, thread.pending_version) == ("paused", 2)

    world.engine.approve_thread(world.thread_id, version=2)

    thread = world.thread()
    assert (thread.status.value, thread.approved_version) == ("running", 2)
    assert world.engine.running_brief(world.thread_id).cash_limit.usd == 500
    assert thread.messages[-1].text == (
        "Version 2 approved and resumed. Searches start on the next run, "
        "within this Brief's share of 600 calls a day."
    )


def test_approving_a_change_to_a_paused_brief_has_the_same_refusals_as_resume():
    from test_chat import extracted

    world = World(replies=[extracted({"field": "cash_limit", "value": 500, "quote": "$500"})])
    world.engine.pause_thread(world.thread_id)
    world.engine.say(world.thread_id, "Make the cash limit $500")
    world.clock.advance(timedelta(days=34))  # past "arrive by", 2027-03-06

    world.engine.approve_thread(world.thread_id, version=2)

    thread = world.thread()
    assert (thread.status.value, thread.approved_version) == ("paused", 1)
    assert thread.messages[-1].kind == MessageKind.NOT_APPROVED
    assert thread.messages[-1].reasons == (
        '"Arrive by" has passed (the last day was 2027-03-06).',
    )


def test_the_daily_check_ends_a_paused_brief_once_arrive_by_has_passed():
    world = World()  # arrives by 2027-03-06, no Stretch
    world.engine.pause_thread(world.thread_id)
    world.clock.advance(timedelta(days=33, hours=12, minutes=5))  # 2027-03-07 00:05

    world.engine.pick_searches()

    thread = world.thread()
    assert (thread.status.value, thread.ended_because) == ("ended", '"arrive by" passed')


def test_after_a_resume_the_next_weekly_summary_is_due_a_week_later():
    world = World()
    world.engine.send_alerts()  # the first decision starts the summary clock
    world.engine.pause_thread(world.thread_id)
    world.clock.advance(timedelta(days=10))

    def summaries():
        return [e for e in world.mailer.sent if "weekly summary" in e.subject]

    world.engine.resume_thread(world.thread_id)
    world.engine.send_alerts()
    assert summaries() == []

    world.clock.advance(timedelta(days=7))
    world.engine.send_alerts()
    assert len(summaries()) == 1


def test_a_stretch_question_waits_while_the_brief_is_paused():
    from test_chat_proposals import J, made_up_seat, stretch_questions

    world = World(seats=[made_up_seat(points_per_seat=95_000)])
    world.a_round()
    world.engine.pause_thread(world.thread_id)

    world.engine.answer_stretch(world.thread_id, number=1, yes=True)
    world.engine.answer_stretch(world.thread_id, number=1, yes=False)

    thread = world.thread()
    assert (thread.status.value, thread.approved_version) == ("paused", 1)
    [question] = stretch_questions(world)
    assert question.stretch.answer is None
    assert thread.messages[-1].kind == MessageKind.NOTE
    assert thread.messages[-1].text == (
        "This Brief is paused. Resume it, then answer this question."
    )

    world.engine.resume_thread(world.thread_id)
    world.engine.answer_stretch(world.thread_id, number=1, yes=True)
    assert world.engine.running_brief(world.thread_id).points_limits[J].stretch == 5_000


def test_opening_a_proposal_of_a_paused_brief_spends_no_call_and_says_its_paused():
    world = World()
    world.a_round()
    [listed] = world.thread().proposals
    world.engine.pause_thread(world.thread_id)
    searches_before = len(world.award_source.searches)

    opened = world.engine.open_proposal(world.thread_id, listed.proposal_id)

    assert len(world.award_source.searches) == searches_before
    assert opened.note == "Not rechecked: this Brief is paused. These are the seats last seen."


def test_a_paused_brief_sends_no_alerts_summaries_or_stretch_questions():
    from test_chat_proposals import made_up_seat

    world = World(seats=[made_up_seat(points_per_seat=95_000)])
    world.a_round()  # a Stretch question waits to be emailed
    world.engine.pause_thread(world.thread_id)
    world.clock.advance(timedelta(days=7))

    assert world.engine.send_alerts() == {}
    assert world.mailer.sent == []
