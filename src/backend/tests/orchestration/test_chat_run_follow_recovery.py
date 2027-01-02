"""Behavioral regression coverage."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import api.routes.v1.chats.run_views as chat_run_views
import core.agent.turn.main_turn as runner
import core.chat.worker.launch as admission
import core.chat.worker.recovery.orphan_runs as recovery
import core.runs.events.store as run_event_stream
import core.runs.events.subscription as subscription
import core.runs.events.writer as writer
import core.runs.ownership as ownership
import core.runs.tasks as tasks
import core.runs.watchdog as watchdog
import fakeredis.aioredis
import orchestration.workers.run_recovery as _run_recovery
import pytest
from core.foundation.auth.backend import UserContext
from core.foundation.db.models import ChatMessage, ChatRun
from core.runs import constants as run_constants
from core.runs.journal.run_journal import RunJournal
from tests.orchestration.conftest import (
    accept_chat_run,
    expire_run_lease,
    start_test_run,
    stub_post_run_side_effects,
)
from tests.orchestration.recovery_test_support import recovery_env

_DEFAULT_WORKER_ARGS = {
    "session_messages": [{"role": "user", "content": "hello"}],
    "effective_user_message": "hello",
    "raw_user_message": "hello",
    "context": {"user_id": "user-1"},
    "model_name": "test-model",
}


def _patch_redis(monkeypatch, client=None):
    redis = client if client is not None else fakeredis.aioredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr("core.runs.events.store.get_redis", lambda **_: redis)
    monkeypatch.setattr("core.runs.events.store.redis_configured", lambda: True)
    return redis


async def _emit_partial_content(journal: RunJournal, run_id: str, owner: str, texts: tuple[str, ...]) -> None:
    for text in texts:
        offset = journal.allocate_event_offset(run_id, owner=owner)
        await writer.xadd_event(run_id, offset, {"type": "content", "delta": text, "chat_id": "chat-1"})


@pytest.mark.asyncio
async def test_public_start_follow_and_history_complete_on_durable_offsets(recovery_env, monkeypatch):
    sessions = recovery_env
    _patch_redis(monkeypatch)

    async def workflow(**_kwargs):
        yield {"type": "content", "delta": "public answer"}
        yield {"type": "meta", "route": "main", "is_markdown": False, "usage": {"input_tokens": 2, "output_tokens": 2}}

    monkeypatch.setattr(runner, "astream_chat_workflow", workflow)
    stub_post_run_side_effects(monkeypatch)
    run = await start_test_run(admission)

    async def collect():
        return [event async for event in subscription.follow_run(run.run_id)]

    events = await asyncio.wait_for(collect(), timeout=5)
    offsets = [event["_offset"] for event in events]
    assert offsets == sorted(set(offsets))
    assert (events[0]["type"], events[-1]["type"]) == ("run_started", "meta")
    with sessions() as db:
        completed = db.get(ChatRun, run.run_id)
        message = db.get(ChatMessage, run.message_id)
        assert completed.status == "completed"
        assert completed.last_event_offset > offsets[-1]
        assert message.content == "public answer"


async def test_a_long_log_is_replayed_whole_from_the_requested_offset(recovery_env, monkeypatch):
    from core.runs.events.store import get_run_event_stream

    _patch_redis(monkeypatch)
    sessions = recovery_env
    with sessions() as db:
        db.add(ChatRun(run_id="long", chat_id="c1", user_id="u1", message_id="m-long", status="completed"))
        db.commit()
    stream = get_run_event_stream()
    for offset in range(1, 451):
        await stream.append("long", {"type": "content", "delta": "x", "_offset": offset})
    await stream.append("long", {"type": run_constants.TERMINAL_TYPE, "_offset": 451})

    async def follow(start):
        return [event["_offset"] async for event in subscription.follow_run("long", from_offset=start)]

    assert await asyncio.wait_for(follow(0), timeout=10) == list(range(1, 451))
    assert await asyncio.wait_for(follow(205), timeout=10) == list(range(206, 451))


@pytest.mark.asyncio
async def test_public_follow_after_recovery_resets_partial_stream_and_keeps_offsets(recovery_env, monkeypatch):
    sessions = recovery_env
    redis = _patch_redis(monkeypatch)
    journal = RunJournal(sessions)
    row = accept_chat_run(
        sessions, "run-partial-stream", request_payload={"message": "hello"}, worker_args=_DEFAULT_WORKER_ARGS
    )
    assert journal.claim(row.run_id, owner="dead-worker", lease_seconds=60)
    journal.append_operation(
        row.run_id, owner="dead-worker", operation_type="worker_started", phase="pre_model", safety="replayable"
    )
    await _emit_partial_content(journal, row.run_id, "dead-worker", ("old partial one", "old partial two"))
    expire_run_lease(sessions, row.run_id)

    async def workflow(**_kwargs):
        yield {"type": "content", "delta": "recovered answer"}
        yield {"type": "meta", "route": "main", "usage": {}}

    monkeypatch.setattr(runner, "astream_chat_workflow", workflow)
    stub_post_run_side_effects(monkeypatch)

    assert await recovery.recover_orphan_runs() == 1

    async def collect_from_crash_offset():
        return [event async for event in subscription.follow_run(row.run_id, from_offset=2)]

    events = await asyncio.wait_for(collect_from_crash_offset(), timeout=5)
    assert events[0]["_offset"] == 3
    assert all(event["_offset"] > 2 for event in events)
    assert any(event.get("reason") == "run_recovered" for event in events)
    assert events[-1]["type"] == "meta"
    raw_entries = await redis.xrange(run_event_stream.redis_stream_key(row.run_id), min="-", max="+")
    decoded = [json.loads(fields["data"]) for _entry_id, fields in raw_entries]
    assert all("old partial" not in str(event) for event in decoded)
    assert decoded[-1]["type"] == run_constants.TERMINAL_TYPE


@pytest.mark.asyncio
async def test_active_run_probe_replays_the_complete_existing_prefix(recovery_env, monkeypatch):
    sessions = recovery_env
    _patch_redis(monkeypatch)
    journal = RunJournal(sessions)
    row = accept_chat_run(sessions, "run-refresh-replay", request_payload={"message": "hello"})
    assert journal.claim(row.run_id, owner="live-worker", lease_seconds=60)
    await _emit_partial_content(journal, row.run_id, "live-worker", ("already produced one", "already produced two"))

    with sessions() as db:
        response = chat_run_views.chat_active_run(
            "chat-1",
            user=UserContext(user_id="user-1", user_center_id="center-1", username="tester"),
            db=db,
        )

    replay_from = response["data"]["last_event_offset"]

    async def collect_existing_prefix():
        follower = subscription.follow_run(row.run_id, from_offset=replay_from)
        try:
            return [await anext(follower), await anext(follower)]
        finally:
            await follower.aclose()

    events = await asyncio.wait_for(collect_existing_prefix(), timeout=1)
    assert replay_from == 0
    assert [event["_offset"] for event in events] == [1, 2]
    assert [event["delta"] for event in events] == ["already produced one", "already produced two"]


@pytest.mark.asyncio
async def test_lease_heartbeat_fails_closed_when_renew_raises(monkeypatch):
    class ExplodingJournal:
        def renew(self, *_args, **_kwargs):
            raise RuntimeError("database unavailable")

    monkeypatch.setattr(ownership, "journal", lambda: ExplodingJournal())
    monkeypatch.setattr(run_constants, "RUN_LEASE_HEARTBEAT_SEC", 0.0)
    lease_lost = asyncio.Event()
    worker = asyncio.create_task(asyncio.Event().wait())
    heartbeat = asyncio.create_task(ownership.lease_heartbeat("run-heartbeat", "worker", worker, lease_lost))

    await asyncio.wait_for(heartbeat, timeout=1)
    await asyncio.sleep(0)
    assert lease_lost.is_set() and worker.cancelled()


@pytest.mark.asyncio
async def test_periodic_recovery_retries_a_lease_that_was_live_at_startup(recovery_env, monkeypatch):
    sessions = recovery_env
    journal = RunJournal(sessions)
    row = accept_chat_run(
        sessions, "run-live-at-startup", request_payload={"message": "hello"},
        worker_args={k: v for k, v in _DEFAULT_WORKER_ARGS.items() if k != "model_name"},
    )
    assert journal.claim(row.run_id, owner="crashed-process", lease_seconds=60)
    expire_run_lease(sessions, row.run_id, delta_seconds=0.06)
    registered = asyncio.Event()

    def register(_run_id, coro, *, name):
        coro.close()
        registered.set()

    monkeypatch.setattr(tasks, "register_run_task", register)
    monkeypatch.setattr(run_constants, "RUN_RECOVERY_INTERVAL_SEC", 0.01)
    monkeypatch.setattr(run_constants, "STALE_REAPER_INTERVAL_SEC", 60.0)
    loop_task = asyncio.create_task(_run_recovery.run_stale_reaper_loop())
    try:
        await asyncio.wait_for(registered.wait(), timeout=1)
    finally:
        loop_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await loop_task


@pytest.mark.asyncio
async def test_reaper_terminal_cancels_worker_without_late_user_cancel_projection(recovery_env, monkeypatch):
    sessions = recovery_env
    redis = _patch_redis(monkeypatch)
    entered = asyncio.Event()

    async def blocked_workflow(**_kwargs):
        entered.set()
        yield {"type": "model_progress"}
        await asyncio.Event().wait()

    monkeypatch.setattr(runner, "astream_chat_workflow", blocked_workflow)
    run = await start_test_run(admission)
    await asyncio.wait_for(entered.wait(), timeout=1)
    worker = tasks.process_state().active_runs[run.run_id]
    hard_expired_at = datetime.now(timezone.utc) - timedelta(seconds=run_constants.HARD_MAX_AGE_SEC + 60)
    with sessions() as db:
        db.query(ChatRun).filter(ChatRun.run_id == run.run_id).update(
            {"started_at": hard_expired_at, "created_at": hard_expired_at}
        )
        db.commit()

    assert await watchdog.reap_stale_runs() == 1
    await asyncio.wait_for(worker, timeout=1)
    entries = await redis.xrange(run_event_stream.redis_stream_key(run.run_id), min="-", max="+")
    events = [json.loads(fields["data"]) for _entry_id, fields in entries]
    assert sum(event.get("type") == run_constants.TERMINAL_TYPE for event in events) == 1
    assert not any(event.get("_cancelled") for event in events)
    assert any("长时间无响应" in str(event.get("error") or "") for event in events)
    with sessions() as db:
        assert db.get(ChatRun, run.run_id).status == "failed"


async def test_follower_drops_the_poisoned_connection_when_xread_fails(recovery_env, monkeypatch):
    inner = fakeredis.aioredis.FakeRedis(decode_responses=True, protocol=2)
    dropped = asyncio.Event()
    disconnects = []

    class _Pool:
        def __init__(self, owner) -> None:
            self.owner = owner

        async def disconnect(self, inuse_connections=True):
            disconnects.append(inuse_connections)
            self.owner.poisoned = False
            dropped.set()

        def __getattr__(self, name):
            return getattr(inner.connection_pool, name)

    class _Poisoned:
        def __init__(self) -> None:
            self.poisoned = True
            self.connection_pool = _Pool(self)

        async def xread(self, *args, **kwargs):
            if self.poisoned:
                raise AttributeError("'list' object has no attribute 'items'")
            return await inner.xread(*args, **kwargs)

        def __getattr__(self, name):
            return getattr(inner, name)

    _patch_redis(monkeypatch, _Poisoned())
    gate = asyncio.Event()

    async def workflow(**_kwargs):
        yield {"type": "content", "delta": "first"}
        await gate.wait()
        yield {"type": "content", "delta": "second"}
        yield {"type": "meta", "route": "main", "is_markdown": False, "usage": {"input_tokens": 1, "output_tokens": 1}}

    monkeypatch.setattr(runner, "astream_chat_workflow", workflow)
    stub_post_run_side_effects(monkeypatch)
    run = await start_test_run(admission)

    async def collect():
        return [event async for event in subscription.follow_run(run.run_id)]

    follower = asyncio.create_task(collect())
    await asyncio.wait_for(dropped.wait(), timeout=5)
    gate.set()
    events = await asyncio.wait_for(follower, timeout=10)

    assert disconnects == [False]
    assert "second" in [event.get("delta") for event in events if event["type"] == "content"]
    assert events[-1]["type"] == "meta"
