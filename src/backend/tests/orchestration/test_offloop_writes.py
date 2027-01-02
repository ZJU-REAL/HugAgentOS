"""Database work of steering, terminal markers, titles and job monitors stays off the event loop.

A statement on the loop stops every chat of the process for as long as it takes, and one that
waits for a row lock can wait for a transaction only the loop could finish.
"""

import asyncio
import threading
from contextlib import contextmanager

import core.chat.worker.reply.steering as steering
import core.jobs.execution.supervisor as supervisor
import core.runs.events.store as store
import core.runs.events.writer as writer
import pytest
from core.chat.sessions import titles
from core.chat.worker.turn_state import TurnInput, TurnState, TurnTarget
from core.foundation.db.models import ChatMessage, ChatRun
from core.jobs import attempts
from core.jobs.store import JobService, JobSubmission
from core.runs.ownership import journal
from sqlalchemy import event
from tests.orchestration.conftest import accept_chat_run


@contextmanager
def statements_by_thread(engine):
    """(statements run on this thread, statements run on any other)."""
    here, on_loop, elsewhere = threading.get_ident(), [], []

    def record(_conn, _cursor, statement, *_args):
        (on_loop if threading.get_ident() == here else elsewhere).append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield on_loop, elsewhere
    finally:
        event.remove(engine, "before_cursor_execute", record)


def _steered_turn(sessions):
    accept_chat_run(sessions, "r1", message_id="m1")
    assert journal().claim("r1", owner="w", lease_seconds=60)
    turn = TurnState.of(TurnTarget("r1", "chat-1", "user-1", "m1"), TurnInput([], "", "", {}, "x"))
    turn.owner, turn.journal = "w", journal()
    turn.full_response = "已写的一半"
    turn.segments.add_text(turn.full_response)
    turn.emitted = []

    async def emit(frame, terminal=False):
        turn.emitted.append(frame)

    turn.emit = emit
    return turn


@pytest.mark.asyncio
async def test_a_steer_commits_off_the_loop(chat_run_env):
    turn = _steered_turn(chat_run_env)
    with statements_by_thread(chat_run_env.kw["bind"]) as (on_loop, elsewhere):
        await steering.apply_steer(turn, {"message": "改做这个", "steer_id": "s1"})
    assert on_loop == [] and elsewhere
    assert [frame["type"] for frame in turn.emitted] == ["steer_applied"]
    with chat_run_env() as db:
        rows = db.query(ChatMessage).order_by(ChatMessage.chat_seq).all()
        assert [(row.role, row.content) for row in rows][:2] == [
            ("assistant", "已写的一半"),
            ("user", "改做这个"),
        ]
        args = db.get(ChatRun, "r1").recovery_snapshot["worker_args"]
        assert args["effective_user_message"] == "改做这个"
        assert args["session_messages"][-1]["content"] == "改做这个"


@pytest.mark.asyncio
async def test_a_cancel_during_a_steer_lets_its_commit_finish_first(chat_run_env, monkeypatch):
    turn = _steered_turn(chat_run_env)
    entered, release, committed = threading.Event(), threading.Event(), []
    append = turn.journal.append_operation

    def slow_append(*args, **kwargs):
        entered.set()
        release.wait(5)
        committed.append(append(*args, **kwargs))

    monkeypatch.setattr(turn.journal, "append_operation", slow_append)
    task = asyncio.create_task(steering.apply_steer(turn, {"message": "改", "steer_id": "s1"}))
    await asyncio.to_thread(entered.wait, 5)
    task.cancel()
    await asyncio.sleep(0.05)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert committed and turn.emitted == []
    # The turn still describes the segment the cancellation handler has to save.
    assert (turn.current_message_id, turn.full_response) == ("m1", "已写的一半")


@pytest.mark.asyncio
async def test_a_terminal_marker_reserves_its_offsets_off_the_loop(chat_run_env):
    accept_chat_run(chat_run_env, "r1")
    assert journal().cancel("r1", reason="test")
    with statements_by_thread(chat_run_env.kw["bind"]) as (on_loop, elsewhere):
        await writer.write_terminal_to_stream(
            "r1", chat_id="chat-1", error_text="停", cancelled=True
        )
    assert on_loop == [] and elsewhere
    events = [event for _cursor, event in await store.get_run_event_stream().read("r1")]
    assert [e["type"] for e in events] == ["error", "__terminal__"]
    assert events[0]["_offset"] < events[1]["_offset"]


@pytest.mark.asyncio
async def test_a_title_is_claimed_off_the_loop(chat_run_env, monkeypatch):
    class Summarizer:
        enabled = True

        async def summarize_conversation(self, _messages):
            return "标题"

    monkeypatch.setattr(titles, "get_summarizer", Summarizer)
    with chat_run_env() as db:
        db.add(ChatMessage(message_id="q", chat_id="chat-1", role="user", content="问题"))
        db.commit()
    with statements_by_thread(chat_run_env.kw["bind"]) as (on_loop, elsewhere):
        await (await titles.schedule_first_title("chat-1", "user-1", "r1"))
    assert on_loop == [] and elsewhere


@pytest.mark.asyncio
async def test_a_job_monitor_polls_off_the_loop(job_sessions):
    class Running:
        provider = None

        def __init__(self, job_id, attempt_id):
            self.job_id, self.attempt_id, self.polls = job_id, attempt_id, 0

        async def poll(self):
            self.polls += 1
            return {"status": "running"}

        async def stop(self):
            return True

    with job_sessions() as db:
        job_id = (
            JobService(db)
            .create(
                JobSubmission(
                    user_id="u",
                    chat_id=None,
                    name="n",
                    script_path="p",
                    script_text="s",
                    sandbox_session_id="sbx",
                )
            )
            .job_id
        )
        JobService(db).mark_running(job_id)
    execution = Running(job_id, attempts.begin_attempt(job_id, "u"))
    with statements_by_thread(job_sessions.kw["bind"]) as (on_loop, elsewhere):
        entry = supervisor.attach(execution)
        while execution.polls < 2:
            await asyncio.sleep(0.02)
        entry.task.cancel()
        await asyncio.gather(entry.task, return_exceptions=True)
    assert on_loop == [] and elsewhere
    assert attempts.snapshot(job_id)["status"] == "interrupted"
