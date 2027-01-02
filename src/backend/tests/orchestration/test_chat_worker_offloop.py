"""Chat worker: the turn's snapshot is written off the loop and the workflow closes before handlers run."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from types import SimpleNamespace

import core.agent.turn.main_turn as runner
import core.chat.worker.launch as admission
import core.chat.worker.lifecycle as worker_module
import core.runs.events.store as run_event_stream
import core.runs.tasks as tasks
import pytest
from core.agent.turn.wrap_up import turn_resources
from core.chat.worker.ending import cancellation
from core.foundation.db.models import ChatRun
from core.foundation.infra.concurrency import background
from core.runs import constants as run_constants
from core.runs import control
from tests.orchestration.conftest import start_test_run


async def _run(workflow, monkeypatch):
    monkeypatch.setattr(runner, "astream_chat_workflow", workflow)
    run = await start_test_run(admission)
    worker = tasks.process_state().active_runs[run.run_id]
    with contextlib.suppress(asyncio.CancelledError, asyncio.TimeoutError):
        await asyncio.wait_for(worker, timeout=5)
    return run


@pytest.mark.asyncio
async def test_workflow_is_closed_before_the_worker_handles_its_exit(chat_run_env, monkeypatch):
    state = {"streamed": False, "closed": False, "closed_when_handled": None}

    async def hanging_workflow(**kwargs):
        try:
            state["streamed"] = True
            yield {"type": "ai_message", "delta": "半截"}
            # An external terminal verdict (the stale reaper) lands; the
            # worker's next ownership check sees it and raises out of the
            # stream loop.
            await asyncio.sleep(run_constants.CANCEL_VISIBILITY_SEC * 2)
            with chat_run_env() as db:
                db.get(ChatRun, kwargs["context"]["run_id"]).status = "failed"
                db.commit()
            yield {"type": "heartbeat"}
            await asyncio.Event().wait()
        finally:
            state["closed"] = True

    original_run_db = cancellation.run_db

    async def observing_run_db(fn, *args, **kwargs):
        if fn is control.get_run and state["closed_when_handled"] is None and state["streamed"]:
            state["closed_when_handled"] = state["closed"]
        return await original_run_db(fn, *args, **kwargs)

    monkeypatch.setattr(cancellation, "run_db", observing_run_db)

    await _run(hanging_workflow, monkeypatch)
    assert state["closed"] is True and state["closed_when_handled"] is True


@pytest.mark.asyncio
async def test_user_cancel_is_confirmed_without_waiting_for_slow_teardown(
    chat_run_env, monkeypatch
):
    monkeypatch.setattr(turn_resources, "_TEARDOWN_GRACE_S", 0.1)
    streamed, transport_gate = asyncio.Event(), asyncio.Event()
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
    try:
        run = await start_test_run(admission)
        await asyncio.wait_for(streamed.wait(), timeout=2)
        worker = tasks.process_state().active_runs[run.run_id]
        started = time.monotonic()
        assert await control.cancel_run(run.run_id, user_id="user-1") is True
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(worker, timeout=2)
        assert time.monotonic() - started < 1.5

        entries = await chat_run_env.redis.xrange(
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
    finally:
        transport_gate.set()  # a failure above must not leave teardown waiting forever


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
    monkeypatch.setattr(
        outbox_worker.common,
        "settings",
        SimpleNamespace(memory=SimpleNamespace(outbox_poll_interval_s=30)),
    )
    monkeypatch.setattr(outbox_worker.leases, "release_worker_leases", lambda _worker_id: None)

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


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", [True, False])
async def test_a_stop_leaves_the_chat_to_the_user(chat_run_env, monkeypatch, stop):
    """A finished job wakes the chat after a turn, but not right after the user pressed stop."""
    woken, streamed = [], asyncio.Event()

    async def record(chat_id):
        woken.append(chat_id)

    async def workflow(**_kwargs):
        yield {"type": "ai_message", "delta": "写了一半"}
        streamed.set()
        if stop:
            await asyncio.Event().wait()

    monkeypatch.setattr(worker_module, "_deliver_owed_wakes", record)
    monkeypatch.setattr(runner, "astream_chat_workflow", workflow)
    run = await start_test_run(admission)
    worker = tasks.process_state().active_runs[run.run_id]
    await asyncio.wait_for(streamed.wait(), timeout=5)
    if stop:
        assert await control.cancel_run(run.run_id, user_id="user-1") is True
    with contextlib.suppress(asyncio.CancelledError):
        await asyncio.wait_for(worker, timeout=5)
    await asyncio.sleep(0)
    assert bool(woken) is not stop
