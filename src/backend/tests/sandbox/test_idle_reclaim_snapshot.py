"""Idle reclamation must back up before it releases, and restore what it backed up."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import core.sandbox.providers.opensandbox.execution as exec_mod
import core.sandbox.providers.opensandbox.snapshot_store as snapshot_store
import core.sandbox.sessions.registry as session_registry
import core.db.engine as db_engine
from core.db.models import ChatSandboxSnapshot, ChatSandboxSnapshotJob
from core.infra.time import utc_now
from core.sandbox.errors import SandboxError
from core.sandbox.providers.opensandbox.execution import _OpenSandboxExecMixin
from core.sandbox.providers.opensandbox.provider import OpenSandboxProvider
from tests.sandbox.provider_test_support import patch_open_settings
from tests.sandbox.test_session_affinity import _age


def _settings(**overrides):
    return SimpleNamespace(sandbox=SimpleNamespace(opensandbox_snapshot_enabled=True, idle_ttl_s=3600, **overrides))


@pytest.mark.parametrize("snapshot_id,expected", [("snap-1", "restored"), (None, "warm")])
async def test_a_restore_point_wins_over_a_warm_sandbox(monkeypatch, snapshot_id, expected):
    patch_open_settings(monkeypatch, _settings())
    provider = OpenSandboxProvider.__new__(OpenSandboxProvider)
    provider._lookup_snapshot = AsyncMock(return_value=snapshot_id)
    warm, restored = (
        AsyncMock(return_value=SimpleNamespace(sandbox=SimpleNamespace(id=name)))
        for name in ("warm", "restored")
    )
    provider._create_session, provider._create_session_from_snapshot = warm, restored
    session = await provider._create_session_for("chat-1", user_id="user-1")
    assert session.sandbox.id == expected
    assert warm.await_count + restored.await_count == 1


class _Controller:
    """Snapshot endpoints of a controller whose snapshots settle when the test says."""

    def __init__(self):
        self.states: dict[str, str] = {}
        self.started: list[str] = []
        self.deleted: list[str] = []
        self.delete_errors = 0

    async def take(self, sandbox_id):
        snapshot_id = f"snap-{len(self.started) + 1}"
        self.started.append(sandbox_id)
        self.states[snapshot_id] = "Creating"
        return snapshot_id

    async def state(self, snapshot_id):
        return self.states.get(snapshot_id, "Missing")

    async def delete(self, snapshot_id):
        if self.delete_errors:
            self.delete_errors -= 1
            raise SandboxError("HTTP 409 SNAPSHOT::DELETE_CONFLICT")
        self.deleted.append(snapshot_id)
        self.states.pop(snapshot_id, None)


def _parker(monkeypatch, chats=("chat-1",)):
    patch_open_settings(monkeypatch, _settings(opensandbox_snapshot_retention_days=7))
    provider = OpenSandboxProvider.__new__(OpenSandboxProvider)
    idle = time.monotonic() - 7200
    provider._sessions = {
        chat: SimpleNamespace(sandbox=SimpleNamespace(id=f"sbx-{chat}"), last_active_ts=idle, stale_marked=False)
        for chat in chats
    }
    locks: dict[str, asyncio.Lock] = {}

    async def get_lock(chat):
        return locks.setdefault(chat, asyncio.Lock())

    async def destroy(chat, sess, reuse_sandbox=False):
        provider._sessions.pop(chat, None)

    controller = _Controller()
    provider._get_session_lock = get_lock
    provider._discover_idle_sessions = AsyncMock()
    provider._renew = AsyncMock()
    provider._destroy_session = AsyncMock(side_effect=destroy)
    provider._take_snapshot = controller.take
    provider._snapshot_state = controller.state
    provider._delete_snapshot = controller.delete
    return provider, controller


async def _idle(*chats):
    for chat in chats:
        await session_registry.remember(chat, f"sbx-{chat}")
        await _age(session_registry.get_ephemeral_state(), chat, 7200)


async def _snapshotting(monkeypatch, *chats):
    """Idle chats after the scan that started their snapshots."""
    provider, controller = _parker(monkeypatch, chats or ("chat-1",))
    await _idle(*provider._sessions)
    await provider._snapshot_idle_sessions_once()
    return provider, controller


def _edit_job(chat, **values):
    with db_engine.SessionLocal() as db:
        for name, value in values.items():
            setattr(db.get(ChatSandboxSnapshotJob, chat), name, value)
        db.commit()


def _queued():
    return snapshot_store.load_deletions(100)


def _restore_point(chat):
    with db_engine.SessionLocal() as db:
        row = db.get(ChatSandboxSnapshot, chat)
        return row.snapshot_id if row else None


async def test_a_slow_snapshot_is_followed_until_ready_not_retaken(monkeypatch, provider_database):
    provider, controller = await _snapshotting(monkeypatch)
    assert controller.started == ["sbx-chat-1"]
    for _ in range(3):
        await provider._snapshot_idle_sessions_once()
    assert controller.started == ["sbx-chat-1"]
    assert "chat-1" in provider._sessions and _restore_point("chat-1") is None

    controller.states["snap-1"] = "Ready"
    await provider._snapshot_idle_sessions_once()

    assert (_restore_point("chat-1"), snapshot_store.load_jobs(), controller.deleted) == ("snap-1", {}, [])
    provider._destroy_session.assert_awaited_once()
    assert provider._destroy_session.await_args.kwargs == {"reuse_sandbox": True}


async def test_a_failed_snapshot_is_deleted_and_the_chat_backs_off(monkeypatch, provider_database):
    provider, controller = await _snapshotting(monkeypatch)
    controller.states["snap-1"] = "Failed"
    await provider._snapshot_idle_sessions_once()
    await provider._snapshot_idle_sessions_once()
    job = snapshot_store.load_jobs()["chat-1"]
    assert controller.deleted == ["snap-1"]
    assert (job.state, job.snapshot_id, job.failures) == ("failed", None, 1)
    assert controller.started == ["sbx-chat-1"] and "chat-1" in provider._sessions

    _edit_job("chat-1", retry_after=job.started_at)
    await provider._snapshot_idle_sessions_once()
    assert controller.started == ["sbx-chat-1", "sbx-chat-1"]
    job = snapshot_store.load_jobs()["chat-1"]
    assert (job.state, job.snapshot_id, job.failures) == ("creating", "snap-2", 1)


@pytest.mark.parametrize("reason", ["used_meanwhile", "sandbox_gone", "clock_skew"])
async def test_stale_or_active_snapshot_is_discarded_when_ready(monkeypatch, provider_database, reason):
    provider, controller = await _snapshotting(monkeypatch)

    if reason == "used_meanwhile":
        await asyncio.sleep(0.01)
        await session_registry.remember("chat-1", "sbx-chat-1")
    elif reason == "sandbox_gone":
        provider._sessions.clear()
        await session_registry.remember("chat-1", "replacement")
    else:
        key = session_registry._KEY.format(session_id="chat-1")
        store = session_registry.get_ephemeral_state()
        entry = json.loads(await store.get(key))
        entry["active_at"] = snapshot_store.load_jobs()["chat-1"].started_at.timestamp() - 5
        await store.put(key, json.dumps(entry), ttl=7200)

    controller.states["snap-1"] = "Ready"
    await provider._snapshot_idle_sessions_once()

    assert controller.deleted == ["snap-1"]
    assert _restore_point("chat-1") is None
    assert snapshot_store.load_jobs() == {}
    if reason == "used_meanwhile":
        assert "chat-1" in provider._sessions
        provider._destroy_session.assert_not_awaited()


@pytest.mark.parametrize("freed_by", ["ready", "never-settles"])
async def test_snapshots_in_flight_are_bounded_until_one_settles(
    monkeypatch, provider_database, freed_by
):
    provider, controller = await _snapshotting(monkeypatch, "chat-1", "chat-2", "chat-3")
    await provider._snapshot_idle_sessions_once()
    assert len(controller.started) == provider._SNAPSHOT_CONCURRENCY == 2
    first = next(job for job in snapshot_store.load_jobs().values() if job.snapshot_id == "snap-1")
    if freed_by == "ready":
        controller.states["snap-1"] = "Ready"
    else:
        controller.delete_errors = 1
        deadline = timedelta(seconds=provider._SNAPSHOT_SETTLE_DEADLINE_S + 1)
        _edit_job(first.chat_id, started_at=utc_now() - deadline)
    await provider._snapshot_idle_sessions_once()

    assert len(controller.started) == 3
    if freed_by == "ready":
        assert {job.state for job in snapshot_store.load_jobs().values()} == {"creating"}
    else:
        assert snapshot_store.load_jobs()[first.chat_id].state == "failed"
        assert _queued() == ["snap-1"]


async def test_a_delete_the_controller_keeps_refusing_never_blocks_the_chat(monkeypatch, provider_database):
    provider, controller = await _snapshotting(monkeypatch)
    controller.delete_errors = 10**6
    controller.states["snap-1"] = "Failed"
    await provider._snapshot_idle_sessions_once()
    _edit_job("chat-1", retry_after=utc_now())
    await provider._snapshot_idle_sessions_once()
    controller.states["snap-2"] = "Ready"
    await provider._snapshot_idle_sessions_once()

    assert (_restore_point("chat-1"), _queued()) == ("snap-2", ["snap-1"])
    assert "chat-1" not in provider._sessions


@pytest.mark.parametrize(
    "delete_errors",
    [pytest.param(0, id="deletes_previous_immediately"), pytest.param(1, id="retries_failed_delete")],
)
async def test_promotion_replaces_and_deletes_the_previous_restore_point(
    monkeypatch, provider_database, delete_errors
):
    with provider_database() as db:
        previous = dict(snapshot_id="snap-old", sandbox_id="old")
        expires_at = utc_now() + timedelta(days=1)
        db.add(ChatSandboxSnapshot(chat_id="chat-1", expires_at=expires_at, **previous))
        db.commit()
    provider, controller = await _snapshotting(monkeypatch)
    controller.states["snap-1"] = "Ready"
    controller.delete_errors = delete_errors
    await provider._snapshot_idle_sessions_once()
    if delete_errors:
        assert _queued() == ["snap-old"] and snapshot_store.load_jobs() == {}
        await provider._snapshot_idle_sessions_once()

    assert (_restore_point("chat-1"), controller.deleted, _queued()) == ("snap-1", ["snap-old"], [])


async def test_a_start_after_a_leadership_handover_rereads_the_job(monkeypatch, provider_database):
    provider, controller = _parker(monkeypatch)
    await _idle("chat-1")
    await asyncio.to_thread(
        snapshot_store.record_creating,
        "chat-1",
        sandbox_id="sbx-chat-1",
        snapshot_id="snap-other-leader",
        started_at=utc_now(),
        failures=0,
    )
    await provider._start_snapshot("chat-1", provider._sessions["chat-1"])

    assert controller.started == []
    assert snapshot_store.load_jobs()["chat-1"].snapshot_id == "snap-other-leader"


async def test_an_accepted_snapshot_is_recorded_even_if_the_start_is_cancelled(monkeypatch, provider_database):
    provider, controller = _parker(monkeypatch)
    accepted, release = asyncio.Event(), asyncio.Event()

    async def slow_take(sandbox_id):
        accepted.set()
        await release.wait()
        return await controller.take(sandbox_id)

    provider._take_snapshot = slow_take
    await _idle("chat-1")
    task = asyncio.create_task(provider._start_snapshot("chat-1", provider._sessions["chat-1"]))
    await accepted.wait()
    task.cancel()
    release.set()
    await asyncio.gather(task, return_exceptions=True)
    for _ in range(20):
        if snapshot_store.load_jobs():
            break
        await asyncio.sleep(0.05)

    assert snapshot_store.load_jobs()["chat-1"].snapshot_id == "snap-1"


async def test_scan_snapshots_idle_and_stale_chats_but_not_fresh_ones(
    monkeypatch, provider_database
):
    provider, controller = _parker(monkeypatch, ("fresh", "idle", "dead"))
    await _idle("idle", "dead")
    provider._sessions["fresh"].last_active_ts = time.monotonic()
    await session_registry.remember("fresh", "sbx-fresh")
    provider._sessions["dead"].stale_marked = True
    await provider._snapshot_idle_sessions_once()

    assert sorted(controller.started) == ["sbx-dead", "sbx-idle"]
    provider._destroy_session.assert_not_awaited()


async def test_pool_reaper_never_touches_chat_sessions(monkeypatch):
    monkeypatch.setattr(exec_mod, "settings", _settings())
    provider = _OpenSandboxExecMixin()
    provider._sessions = {"chat-1": SimpleNamespace(last_active_ts=0.0)}
    provider._destroy_session = AsyncMock()
    provider._reconcile_sessions = AsyncMock(return_value=0)
    provider._pool = SimpleNamespace(sweep_and_refill=AsyncMock(return_value=0))
    provider._jupyter_user_pool = SimpleNamespace(reap_idle=AsyncMock(return_value=2))

    assert await provider.reap_idle_sessions() == 2
    assert "chat-1" in provider._sessions
    provider._destroy_session.assert_not_awaited()
