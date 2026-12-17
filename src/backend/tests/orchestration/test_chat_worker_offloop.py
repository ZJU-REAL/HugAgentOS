"""Chat worker: the turn's snapshot is written off the loop and the workflow closes before handlers run."""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
import time
from types import SimpleNamespace

import core.agent_runtime.runner as runner
import core.chat.runtime.admission as admission
import core.runs.runtime as runtime
import core.runs.events.store as run_event_stream
import core.runs.tasks as tasks
from core.agent_runtime import turn_resources
from core.infra import background
from core.runs import constants as run_constants
import fakeredis.aioredis
import pytest
from core.db.models import ChatRun, ChatSession
from core.runs.journal import RunJournal
from tests.db_support import file_engine, session_factory, share_factory


@pytest.fixture()
def worker_env(tmp_path, monkeypatch):
    engine = file_engine(tmp_path / "worker-offloop.sqlite")
    sessions = session_factory(engine)
    share_factory(monkeypatch, sessions)
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr("core.runs.events.store.get_redis", lambda **_: redis)
    tasks.process_state().active_runs.clear()
    with sessions() as db:
        db.add(ChatSession(chat_id="chat-1", user_id="user-1", title="test"))
        db.commit()
    sessions.redis = redis
    yield sessions
    tasks.process_state().active_runs.clear()
    engine.dispose()


async def _run(workflow, monkeypatch):
    monkeypatch.setattr(runner, "astream_chat_workflow", workflow)
    run = await admission.start_run(
        chat_id="chat-1",
        user_id="user-1",
        session_messages=[{"role": "user", "content": "hello"}],
        effective_user_message="hello",
        raw_user_message="hello",
        context={"user_id": "user-1"},
        request_payload={"message": "hello"},
        model_name="test-model",
    )
    worker = tasks.process_state().active_runs[run.run_id]
    with contextlib.suppress(asyncio.CancelledError, asyncio.TimeoutError):
        await asyncio.wait_for(worker, timeout=5)
    return run


@pytest.mark.asyncio
async def test_completion_snapshot_is_written_off_the_event_loop(worker_env, monkeypatch):
    loop_thread = threading.get_ident()
    snapshot_threads = []
    original = RunJournal.save_snapshot

    def recording_save_snapshot(self, *args, **kwargs):
        snapshot_threads.append(threading.get_ident())
        return original(self, *args, **kwargs)

    monkeypatch.setattr(RunJournal, "save_snapshot", recording_save_snapshot)

    async def answering_workflow(**_kwargs):
        yield {"type": "ai_message", "delta": "答案"}
        yield {"type": "meta", "route": "main"}

    run = await _run(answering_workflow, monkeypatch)

    assert snapshot_threads and loop_thread not in snapshot_threads
    with worker_env() as db:
        assert db.get(ChatRun, run.run_id).status == "completed"


@pytest.mark.asyncio
async def test_workflow_is_closed_before_the_worker_handles_its_exit(worker_env, monkeypatch):
    state = {"streamed": False, "closed": False, "closed_when_handled": None}

    async def hanging_workflow(**_kwargs):
        try:
            state["streamed"] = True
            yield {"type": "ai_message", "delta": "半截"}
            await asyncio.Event().wait()
        finally:
            state["closed"] = True

    def cancelled_after_output(_run_id):
        # The worker's own poll sees an external terminal verdict right after
        # the first chunk; it then raises out of the stream loop.
        return state["streamed"]

    import core.chat.runtime.worker as worker_module

    original_run_db = worker_module.run_db

    async def observing_run_db(fn, *args, **kwargs):
        # The exit handler's first step, before it awaits anything: without an
        # explicit close the workflow is still open here, left to the garbage
        # collector's finaliser to tear down later in another task.
        if fn is runtime.get_run and state["closed_when_handled"] is None and state["streamed"]:
            state["closed_when_handled"] = state["closed"]
        return await original_run_db(fn, *args, **kwargs)

    monkeypatch.setattr(runtime, "is_run_cancelled", cancelled_after_output)
    monkeypatch.setattr(worker_module, "run_db", observing_run_db)

    await _run(hanging_workflow, monkeypatch)

    assert state["closed"] is True
    assert state["closed_when_handled"] is True


@pytest.mark.asyncio
async def test_user_cancel_is_confirmed_without_waiting_for_slow_teardown(worker_env, monkeypatch):
    monkeypatch.setattr(turn_resources, "_TEARDOWN_GRACE_S", 0.1)
    streamed = asyncio.Event()
    transport_gate = asyncio.Event()
    released = []

    class SlowClient:
        async def close(self, abort=False):
            await transport_gate.wait()
            released.append(self)

    turn = SimpleNamespace(closed=False, streaming_agent=None, mcp_clients=[SlowClient()])

    async def workflow(**_kwargs):
        try:
            yield {"type": "ai_message", "delta": "写了一半"}
            streamed.set()
            await asyncio.Event().wait()
        finally:
            await turn_resources.close_turn(turn)

    monkeypatch.setattr(runner, "astream_chat_workflow", workflow)
    run = await admission.start_run(
        chat_id="chat-1",
        user_id="user-1",
        session_messages=[{"role": "user", "content": "hello"}],
        effective_user_message="hello",
        raw_user_message="hello",
        context={"user_id": "user-1"},
        request_payload={"message": "hello"},
        model_name="test-model",
    )
    await asyncio.wait_for(streamed.wait(), timeout=2)
    worker = tasks.process_state().active_runs[run.run_id]
    started = time.monotonic()
    assert await runtime.cancel_run(run.run_id, user_id="user-1") is True
    with contextlib.suppress(asyncio.CancelledError):
        await asyncio.wait_for(worker, timeout=2)
    assert time.monotonic() - started < 1.5

    entries = await worker_env.redis.xrange(
        run_event_stream.redis_stream_key(run.run_id), min="-", max="+"
    )
    events = [json.loads(fields["data"]) for _entry_id, fields in entries]
    assert any(e.get("type") == "error" and e.get("_cancelled") for e in events)
    assert any(e.get("type") == run_constants.TERMINAL_TYPE for e in events)
    assert released == []

    transport_gate.set()
    for task in [t for t in background.process_state().tasks if not t.done()]:
        await asyncio.wait_for(task, timeout=2)
    assert len(released) == 1


@pytest.mark.asyncio
async def test_outbox_worker_wakes_from_a_worker_thread(monkeypatch):
    from core.memory.outbox import settlement
    from core.memory.outbox import worker as outbox_worker

    drains = []

    async def drain(**_kwargs):
        drains.append(time.monotonic())
        return 0

    monkeypatch.setattr(settlement, "reconcile_settlement_jobs", lambda: None)
    monkeypatch.setattr(outbox_worker, "drain_outbox", drain)
    # A long poll interval: only an explicit wake-up can start the second drain.
    monkeypatch.setattr(
        outbox_worker.common,
        "settings",
        SimpleNamespace(memory=SimpleNamespace(outbox_poll_interval_s=30)),
    )
    monkeypatch.setattr(outbox_worker.leases, "_release_worker_leases", lambda _worker_id: None)

    worker = outbox_worker.MemoryOutboxWorker()
    await worker.start()
    try:
        while not drains:
            await asyncio.sleep(0.01)
        await asyncio.to_thread(worker.wake)
        deadline = time.monotonic() + 2
        while len(drains) < 2 and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        assert len(drains) == 2
    finally:
        await worker.stop()
