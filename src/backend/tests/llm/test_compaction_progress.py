"""User-visible compaction lifecycle and manual command routing."""

import asyncio
import threading
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from core.agent.turn.streaming.compaction_stream import stream_with_compaction
from core.chat.compaction import progress
from core.chat.compaction.coordinator import CompactionCoordinator
from core.chat.compaction.manual import ManualCompaction
from core.chat.compaction.progress import finish_progress, progress_scope, start_progress
from core.chat.projection.reducer import fold_projection, new_projection
from core.chat.service import ChatService
from core.foundation.db.models import ChatMessage, ChatRun, ChatSession
from tests.db_support import share_factory

persist_progress = progress.persist_progress
HISTORY = [{"role": "user", "content": "old" * 100}, {"role": "assistant", "content": "answer"}]


@pytest.fixture(autouse=True)
def stored(monkeypatch):
    """Progress events handed to the database, which these tests do not have."""
    events = []
    monkeypatch.setattr(progress, "persist_progress", events.append)
    return events


@pytest.fixture
def events():
    return []


def _scope(events, *args, **kwargs):
    async def sink(event):
        events.append(event)

    return progress_scope(sink, *args, **kwargs)


def _stream(model, message="hi"):
    return stream_with_compaction(
        model,
        session_messages=[],
        user_message="decorated request",
        raw_user_message=message,
        context={"chat_id": "c", "run_id": "r"},
    )


@pytest.fixture
def coordinator(monkeypatch):
    """A coordinator whose database steps are stubbed; ``released`` lists lease releases."""
    subject = CompactionCoordinator("c")
    subject.released = []
    snapshot = SimpleNamespace(
        replacement_history=HISTORY,
        source_rows=[],
        covered_seq=2,
        running_answer_id=None,
        base_checkpoint_version=0,
    )
    monkeypatch.setattr(subject, "_acquire", lambda: snapshot)
    monkeypatch.setattr(subject, "_commit", lambda *args, **kwargs: None)
    monkeypatch.setattr(subject, "_release", lambda: subject.released.append(True))
    monkeypatch.setattr(
        "core.agent.context.compaction.split_history_for_compaction", lambda *a, **k: (HISTORY, [])
    )
    return subject


def _patch_summary(monkeypatch, result="summary", started=None, hang=False):
    async def summarize(*args, **kwargs):
        if started is not None:
            started.set()
        if hang:
            await asyncio.Event().wait()
        return result

    monkeypatch.setattr("core.chat.compaction.summary.summarize", summarize)


# ── Manual command ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outcome,statuses,reason,reply",
    [
        ("compacted", ["running", "completed"], None, None),
        ("nothing", ["skipped"], "not_needed", "没有新的对话需要压缩。"),
        ("busy", ["skipped"], "busy", "已有上下文压缩任务正在执行，请稍后重试。"),
        ("disabled", ["skipped"], "disabled", "上下文压缩未启用。"),
    ],
)
async def test_manual_command_reports_its_outcome_without_the_reply_model(
    monkeypatch, outcome, statuses, reason, reply
):
    calls = []

    async def compact(chat_id, *, run_id):
        calls.append((chat_id, run_id))
        if outcome == "compacted":
            await finish_progress(await start_progress(chat_id, run_id, "manual"), "completed")
        elif outcome == "busy":
            await progress.report_outcome(chat_id, run_id, "post_turn", "skipped", "busy")
        return ManualCompaction(outcome=outcome)

    monkeypatch.setattr("core.chat.compaction.manual.compact_chat_now", compact)

    async def model(**kwargs):
        raise AssertionError("manual command must not invoke reply model")
        yield {}

    chunks = [chunk async for chunk in _stream(model, " /compact ")]
    reported = [c for c in chunks if c["type"] == "compaction_progress"]
    assert calls == [("c", "r")]
    assert [c["status"] for c in reported] == statuses
    assert chunks[-1]["type"] == "meta" and "usage" not in chunks[-1]
    if reason:
        assert reported[0]["reason"] == reason
        assert "".join(c["delta"] for c in chunks if c["type"] == "content") == reply


# ── Stream ownership ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_auto_progress_arrives_before_waiting_model_finishes():
    gate = asyncio.Event()

    async def model(**kwargs):
        event = await start_progress("c", "r", "mid_turn")
        await gate.wait()
        await finish_progress(event, "failed")
        yield {"type": "content", "delta": "answer"}

    stream = _stream(model)
    assert (await anext(stream))["status"] == "running"
    gate.set()
    failed, answer = [c async for c in stream]
    assert failed["status"] == "failed" and answer["delta"] == "answer"


@pytest.mark.asyncio
@pytest.mark.parametrize("cleanup_fails", [False, True])
async def test_backpressured_consumer_close_finishes_producer(cleanup_fails):
    released = asyncio.Event()

    async def model(**kwargs):
        try:
            for i in range(300):
                yield {"type": "content", "delta": str(i)}
        finally:
            released.set()
            if cleanup_fails:
                raise RuntimeError("cleanup failed")

    stream = _stream(model)
    await anext(stream)
    await asyncio.sleep(0)
    await asyncio.wait_for(stream.aclose(), timeout=1)
    assert released.is_set()


@pytest.mark.asyncio
@pytest.mark.parametrize("self_cancel", [False, True])
async def test_workflow_cancellation_reaches_consumer(self_cancel):
    async def model(**kwargs):
        if self_cancel:
            asyncio.current_task().cancel()
            await asyncio.sleep(0)
        raise asyncio.CancelledError
        yield {}

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(anext(_stream(model)), 1)


# ── Coordinator ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outcome,status",
    [
        ("completed", "completed"),
        ("failed", "failed"),
        ("commit_failed", "failed"),
        ("cancelled", "interrupted"),
    ],
)
async def test_coordinator_reports_real_work_and_always_closes(
    monkeypatch, coordinator, events, outcome, status
):
    if outcome == "commit_failed":

        def reject(*args, **kwargs):
            raise RuntimeError("CAS rejected")

        monkeypatch.setattr(coordinator, "_commit", reject)
    started = asyncio.Event()
    _patch_summary(
        monkeypatch, None if outcome == "failed" else "summary", started, outcome == "cancelled"
    )
    with _scope(events, "c", "real-run"):
        task = asyncio.create_task(coordinator.compact())
        await started.wait()
        assert (events[0]["status"], events[0]["run_id"]) == ("running", "real-run")
        if outcome == "cancelled":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            assert bool(await task) == (outcome == "completed")
    assert events[-1]["status"] == status
    assert events[-1]["ended_at"] >= events[0]["started_at"]
    assert bool(coordinator.released) == (outcome != "completed")


@pytest.mark.asyncio
async def test_refused_snapshot_without_a_live_lease_is_nothing_not_busy(
    monkeypatch, coordinator, events
):
    monkeypatch.setattr(coordinator, "_acquire", lambda: None)
    for live, expected in ((False, "nothing"), (True, "busy")):
        monkeypatch.setattr(coordinator, "_lease_is_live", lambda live=live: live)
        with _scope(events, "c", "r"):
            assert await coordinator.compact() is None
        assert coordinator.outcome == expected
    assert [e["reason"] for e in events] == ["busy"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "broken",
    [
        "core.agent.context.budget.estimation.estimate_context_budget",
        "core.chat.compaction.coordinator.normalize_rows",
    ],
)
async def test_preparation_failure_is_reported_and_releases_the_lease(
    monkeypatch, coordinator, events, broken
):
    def fail(*args, **kwargs):
        raise ValueError("invalid input")

    monkeypatch.setattr(broken, fail)
    with _scope(events):
        assert await coordinator.compact() is None
    assert (events[-1]["status"], events[-1]["reason"]) == ("failed", "preparation")
    assert coordinator.released == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["_acquire", "_commit"])
@pytest.mark.parametrize("fails", [False, True])
async def test_cancelled_database_work_settles_before_terminal_or_release(
    monkeypatch, coordinator, events, stage, fails
):
    entered, proceed = threading.Event(), threading.Event()
    settled = []
    original = getattr(coordinator, stage)

    def slow(*args, **kwargs):
        entered.set()
        assert proceed.wait(3)
        settled.append(stage)
        if fails:
            raise RuntimeError(f"{stage} failed")
        return original(*args, **kwargs)

    monkeypatch.setattr(coordinator, stage, slow)
    _patch_summary(monkeypatch)
    with _scope(events):
        task = asyncio.create_task(coordinator.compact())
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
            task.cancel()  # Repeated cancellation must not abandon the DB thread.
            proceed.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 2)
        finally:
            proceed.set()
    assert settled == [stage]
    if stage == "_acquire":
        assert coordinator.released == ([] if fails else [True])
        assert events == []
    else:
        assert coordinator.released == ([True] if fails else [])
        assert events[-1]["status"] == ("failed" if fails else "completed")


# ── Where the progress is shown ──────────────────────────────────────────────


def test_run_snapshot_preserves_compaction_order_and_tool_count():
    state = new_projection("r")
    state = fold_projection(state, {"type": "tool_call", "tool_id": "t", "tool_name": "search"})
    running = {"type": "compaction_progress", "id": "p", "status": "running"}
    old = fold_projection(state, running)
    state = fold_projection(old, {**running, "status": "completed"})
    assert len(state["tools"]) == 1
    assert [block["kind"] for block in state["blocks"]] == ["tool", "compaction"]
    assert state["blocks"][1]["progress"]["status"] == "completed"
    assert old["blocks"][1]["progress"]["status"] == "running"


def test_post_turn_progress_is_durable_on_message(db_session, monkeypatch):
    segments = [{"type": "tool", "index": 0}, {"type": "text", "text": "answer"}]
    ids = {"chat_id": "durable", "message_id": "message"}
    db_session.add(ChatSession(chat_id="durable", user_id="u", title="t"))
    db_session.add(
        ChatMessage(
            **ids,
            role="assistant",
            content="answer",
            chat_seq=1,
            extra_data={"other": "keep", "segments": segments},
        )
    )
    db_session.add(ChatRun(**ids, run_id="run", user_id="u"))
    db_session.commit()
    share_factory(monkeypatch, lambda: nullcontext(db_session))
    event = {
        "type": "compaction_progress",
        "id": "p",
        "chat_id": "durable",
        "run_id": "run",
        "phase": "post_turn",
        "status": "running",
        "started_at": 1,
        "expires_at": 2,
    }
    persist_progress(event)
    persist_progress({**event, "status": "completed", "ended_at": 3})
    persist_progress(event)  # A cancelled DB thread can deliver running late.
    message = db_session.query(ChatMessage).filter_by(message_id="message").one()
    assert message.extra_data["other"] == "keep"
    segments = message.extra_data["segments"]
    assert [s["type"] for s in segments] == ["tool", "compaction", "text"]
    assert segments[1]["progress"]["status"] == "completed"
    assert progress.read_progress(ChatService(db_session), "durable")[0]["message_id"] == "message"


@pytest.mark.asyncio
async def test_progress_follows_a_steered_message_but_not_a_private_run(events, stored):
    context = {"message_id": "first"}
    with _scope(events, "c", "main", context=context):
        event = await start_progress("c", "", "mid_turn")
        context["message_id"] = "second"
        await finish_progress(event, "completed")
        await start_progress("c", "private", "mid_turn")
    assert [e.get("message_id") for e in stored] == ["first", "second", None]
