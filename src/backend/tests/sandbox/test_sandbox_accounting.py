"""Issue #265: controller inventory and session reservations must converge."""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import core.workspace.sandbox.providers.opensandbox.instances.lifecycle as runtime
import core.workspace.sandbox.providers.opensandbox.instances.snapshot_store as snapshot_store
import core.workspace.sandbox.sessions.registry as session_registry
import httpx
import pytest
from core.capabilities.plugin_resources.workers import prewarm
from core.workspace.sandbox.providers.opensandbox.capacity.user_pool import JupyterUserPool
from core.workspace.sandbox.providers.opensandbox.connection import Controller
from core.workspace.sandbox.providers.opensandbox.models import SandboxSessionRecord as _Session
from core.workspace.sandbox.providers.opensandbox.provider import OpenSandboxProvider
from tests.sandbox.test_session_affinity import _age

MISSING = httpx.Response(404, json={"code": "DOCKER::SANDBOX_NOT_FOUND"})
# Failures that do not prove the sandbox is gone.
AMBIGUOUS = [
    httpx.Response(404, text="proxy route not found"),
    httpx.Response(401, json={"code": "UNAUTHORIZED"}),
    httpx.Response(500, json={"code": "DOCKER::INTERNAL_ERROR"}),
    httpx.ReadTimeout("controller busy"),
]


def _worker(monkeypatch, response):
    monkeypatch.setattr(
        runtime, "settings", SimpleNamespace(sandbox=SimpleNamespace(idle_ttl_s=3600))
    )
    worker = OpenSandboxProvider.__new__(OpenSandboxProvider)
    worker._sessions = {}
    worker._session_locks = {}
    worker._registry_lock = threading.Lock()
    worker._controller = Controller("http://controller", "", 5)
    worker._controller._client = SimpleNamespace(post=AsyncMock(side_effect=[response] * 4))
    worker._destroy_sandbox = AsyncMock()
    worker._renew = AsyncMock()
    worker._jupyter_user_pool = JupyterUserPool(
        factory=AsyncMock(return_value=SimpleNamespace(id="gone")),
        destroy_fn=worker._destroy_sandbox,
        max_idle_per_user=1,
        max_in_flight_per_user=1,
    )
    return worker


async def _bind(worker, chat="chat"):
    sbx = await worker._jupyter_user_pool.acquire("user")
    sess = _Session(
        sandbox=sbx, user_id="user", pool_source="user", last_active_ts=time.monotonic() - 7200
    )
    worker._sessions[chat] = sess
    await session_registry.remember(chat, str(sbx.id))
    await _age(session_registry.get_ephemeral_state(), chat, 7200)
    return sess


def _in_flight(worker):
    return worker._jupyter_user_pool.stats()["user"]["in_flight"]


async def test_missing_container_releases_reservation_and_next_acquire_succeeds(
    monkeypatch, provider_database
):
    worker = _worker(monkeypatch, MISSING)
    sess = await _bind(worker)
    # The actual snapshot HTTP boundary reports the production failure.
    await worker._start_snapshot("chat", sess)
    await worker._start_snapshot("chat", sess)
    assert worker._sessions == {}
    assert worker._jupyter_user_pool.stats()["user"] == {"idle": 0, "in_flight": 0}
    await worker._jupyter_user_pool.acquire("user")
    assert _in_flight(worker) == 1
    worker._destroy_sandbox.assert_awaited_once()
    assert snapshot_store.load_jobs() == {}


@pytest.mark.parametrize(
    "response", [httpx.Response(404, json={"code": "SNAPSHOT::NOT_FOUND"}), *AMBIGUOUS]
)
async def test_ambiguous_snapshot_failures_preserve_session_and_reservation(
    monkeypatch, provider_database, response
):
    worker = _worker(monkeypatch, response)
    sess = await _bind(worker)
    await worker._start_snapshot("chat", sess)
    assert worker._sessions["chat"] is sess
    assert _in_flight(worker) == 1
    worker._destroy_sandbox.assert_not_awaited()
    if isinstance(response, httpx.Response):
        # A rejected request backs the chat off instead of retrying next scan.
        job = snapshot_store.load_jobs()["chat"]
        assert (job.state, job.snapshot_id, job.failures) == ("failed", None, 1)
        assert job.retry_after is not None


@pytest.mark.parametrize(
    "response,stale", [(MISSING, True), *((item, False) for item in AMBIGUOUS)]
)
async def test_only_confirmed_missing_renewal_marks_stale(monkeypatch, response, stale):
    worker = _worker(monkeypatch, response)
    del worker._renew
    worker._ttl_s = 3600
    sess = await _bind(worker)
    for _ in range(1 if stale else 4):
        await worker._renew_in_background("chat", sess)
    assert sess.stale_marked is stale
    assert worker._sessions["chat"] is sess


async def test_missing_cleanup_preserves_newer_binding(monkeypatch, provider_database):
    worker = _worker(monkeypatch, MISSING)
    sess = await _bind(worker)
    await session_registry.remember("chat", "replacement")
    # Age the new binding so the old local handle is eligible for retirement.
    await _age(session_registry.get_ephemeral_state(), "chat", 7200)
    await worker._start_snapshot("chat", sess)
    assert await session_registry.lookup("chat") == "replacement"
    assert _in_flight(worker) == 0


def _controller_lists(worker, *sandboxes):
    async def inventory():
        for sandbox_id, state in sandboxes:
            yield None, SimpleNamespace(
                id=sandbox_id,
                status=SimpleNamespace(state=state),
                metadata={"hugagent-owner": "backend", "hugagent-pool-kind": "light"},
            )

    worker._iter_server_sandbox_infos = inventory


async def test_inventory_comes_from_the_controller_not_from_local_handles(monkeypatch):
    a, b = _worker(monkeypatch, None), _worker(monkeypatch, None)
    a._sessions = {"old": SimpleNamespace(sandbox=SimpleNamespace(id="gone"), stale_marked=False)}
    for worker in (a, b):
        _controller_lists(worker, ("live", "Running"), ("stopped", "Terminated"))
    first = await a.admin_list_sandboxes()
    assert [item.sandbox_id for item in first] == ["live"]
    assert first == await b.admin_list_sandboxes()
    assert await a.admin_get_sandbox("gone") is None


async def test_inventory_ownership_follows_live_tracking_across_workers(monkeypatch):
    a, b = _worker(monkeypatch, None), _worker(monkeypatch, None)
    await session_registry.track("idle", "worker-a")
    for worker in (a, b):
        _controller_lists(worker, ("idle", "Running"))
        [item] = await worker.admin_list_sandboxes()
        assert item.backend_managed and item.state == "pooled-idle"
    await session_registry.untrack("idle", "worker-a")
    [orphan] = await b.admin_list_sandboxes()
    assert (orphan.backend_managed, orphan.ownership) == (False, "self-orphan")


async def test_controller_failure_is_not_reported_as_empty_inventory(monkeypatch):
    worker = _worker(monkeypatch, None)

    async def inventory():
        raise TimeoutError("controller unavailable")
        yield

    worker._iter_server_sandbox_infos = inventory
    with pytest.raises(TimeoutError):
        await worker.admin_list_sandboxes()


async def test_repeated_release_during_workspace_cleanup_only_returns_one_reservation(monkeypatch):
    worker = _worker(monkeypatch, None)
    sess = await _bind(worker)

    async def wipe(_):
        await worker._release_session("chat", sess, reuse_sandbox=False)
        return True

    worker._wipe_workspace = wipe
    await worker._release_session("chat", sess, reuse_sandbox=True)
    assert worker._jupyter_user_pool.stats()["user"] == {"idle": 0, "in_flight": 0}
    worker._destroy_sandbox.assert_awaited_once()


async def test_scan_protects_all_idle_candidates_before_batching_and_is_fair(
    monkeypatch, provider_database
):
    worker = _worker(monkeypatch, None)
    protected, parked = [], []

    async def renew(sess):
        protected.append(sess.sandbox.id)

    async def start(chat, sess):
        parked.append(chat)

    worker._renew, worker._start_snapshot = renew, start
    for i in range(8):
        worker._sessions[f"chat-{i}"] = _Session(
            sandbox=SimpleNamespace(id=f"sbx-{i}"), last_active_ts=time.monotonic() - 7200
        )
        await session_registry.remember(f"chat-{i}", f"sbx-{i}")
        await _age(session_registry.get_ephemeral_state(), f"chat-{i}", 7200)
    for _ in range(4):
        await worker._snapshot_idle_sessions_once()
        await asyncio.sleep(0)
    assert set(protected) == {f"sbx-{i}" for i in range(8)}
    assert set(parked) == {f"chat-{i}" for i in range(8)}


def test_hard_expiry_covers_backlog_growth():
    worker = OpenSandboxProvider.__new__(OpenSandboxProvider)
    worker._ttl_s = 3600
    worker._snapshot_expiry_enabled = True
    worker._snapshot_capacity = 20
    worker._snapshot_expiry_grace_s = 300
    worker._sessions = {}
    assert worker._session_expiry_s() == 5100
    worker._sessions = {str(i): None for i in range(40)}
    assert worker._session_expiry_s() == 6360


async def test_lost_claim_after_detach_returns_reservation_without_destroying_container(
    monkeypatch,
):
    worker = _worker(monkeypatch, None)
    sess = await _bind(worker)
    monkeypatch.setattr(session_registry, "forget", AsyncMock(side_effect=asyncio.CancelledError))
    monkeypatch.setattr(session_registry, "claim_valid", lambda: False)
    with pytest.raises(asyncio.CancelledError):
        await worker._release_session("chat", sess)
    assert _in_flight(worker) == 0
    worker._destroy_sandbox.assert_not_awaited()


async def test_cancelled_resource_stop_preserves_session_and_reservation(monkeypatch):
    worker = _worker(monkeypatch, None)
    monkeypatch.setattr(prewarm, "stop", AsyncMock(side_effect=asyncio.CancelledError))
    sess = await _bind(worker)
    with pytest.raises(asyncio.CancelledError):
        await worker._destroy_session("chat", sess)
    assert worker._sessions["chat"] is sess
    assert _in_flight(worker) == 1
    worker._destroy_sandbox.assert_not_awaited()


async def test_cancellation_while_waiting_for_pool_lock_still_returns_reservation(monkeypatch):
    worker = _worker(monkeypatch, None)
    valid = True
    monkeypatch.setattr(session_registry, "claim_valid", lambda: valid)
    sess = await _bind(worker)
    async with worker._jupyter_user_pool._lock:
        release = asyncio.create_task(worker._release_session("chat", sess))
        for _ in range(5):
            await asyncio.sleep(0)
        assert "chat" not in worker._sessions
        valid = False
        release.cancel()
    with pytest.raises(asyncio.CancelledError):
        await release
    assert _in_flight(worker) == 0
    worker._destroy_sandbox.assert_not_awaited()
