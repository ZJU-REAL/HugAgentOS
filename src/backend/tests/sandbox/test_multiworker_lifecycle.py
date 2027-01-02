"""Shared binding transitions stay consistent when several workers serve one chat."""

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import core.workspace.sandbox.providers.opensandbox.instances.lifecycle as runtime
import core.workspace.sandbox.sessions.registry as session_registry
from core.capabilities.plugin_resources.workers import prewarm
from tests.clock_support import FakeClock
from tests.sandbox.test_session_affinity import (  # noqa: F401
    _fake_opensandbox,
    _sandbox_settings,
    _worker,
)


@pytest.fixture(autouse=True)
def _no_prewarm(monkeypatch):
    monkeypatch.setattr(prewarm, "schedule", lambda *args: None)


async def _assert_blocked(task):
    for _ in range(10):
        await asyncio.sleep(0)
    assert not task.done()


async def test_cached_worker_cannot_rebind_a_container_reused_by_another_chat():
    a, b, c = _worker("a"), _worker("b"), _worker("c")
    a._jupyter_user_pool = SimpleNamespace(release=AsyncMock())
    a._wipe_workspace = AsyncMock(return_value=True)
    original = await a._get_or_create_session("old", "user")
    for worker in (b, c):
        await worker._get_or_create_session("old", "user")
    await a._release_session("old", original, reuse_sandbox=True)
    await session_registry.remember("new", original.sandbox.id)

    assert await b.touch_session("old") is False
    assert await session_registry.lookup("old") is None
    restored = await c._get_or_create_session("old", "user")
    assert restored.sandbox.id != original.sandbox.id
    assert await session_registry.lookup("new") == original.sandbox.id
    assert await session_registry.lookup("old") == restored.sandbox.id


async def test_creation_and_registration_are_one_shared_claim(monkeypatch):
    a, b = _worker("a"), _worker("b")
    original_remember = session_registry.remember
    entered, resume = asyncio.Event(), asyncio.Event()

    async def remember(chat, sandbox):
        entered.set()
        await resume.wait()
        await original_remember(chat, sandbox)

    monkeypatch.setattr(session_registry, "remember", remember)
    first = asyncio.create_task(a._get_or_create_session("chat", "user"))
    await entered.wait()
    second = asyncio.create_task(b._get_or_create_session("chat", "user"))
    await _assert_blocked(second)
    resume.set()
    assert (await first).sandbox.id == (await second).sandbox.id
    assert b.created == []


async def test_queued_snapshot_renewal_keeps_binding_without_resetting_idle(
    monkeypatch, sandbox_session_store
):
    monkeypatch.setattr(runtime.settings.sandbox, "idle_ttl_s", 60)
    clock = FakeClock().install(monkeypatch, "core.foundation.infra.ephemeral")
    a = _worker("a")
    sess = await a._get_or_create_session("chat", "user")
    sess.last_active_ts = time.monotonic() - 120
    entry = {"sandbox_id": sess.sandbox.id, "active_at": time.time() - 120}
    key = session_registry._KEY.format(session_id="chat")
    await sandbox_session_store.put(key, json.dumps(entry), ttl=1)
    await a._protect_queued_snapshots([("chat", sess)])
    clock.advance(1.05)
    assert await session_registry.lookup("chat") == sess.sandbox.id
    assert not await session_registry.in_use_elsewhere("chat", 60)


async def test_file_transfer_holds_shared_claim_until_io_finishes():
    a = _worker("a")
    entered, resume = asyncio.Event(), asyncio.Event()
    sess = await a._get_or_create_session("chat", "user")

    async def read(path):
        entered.set()
        await resume.wait()
        return b"safe"

    async def retire():
        async with session_registry.claim("chat"):
            pass

    sess.sandbox.files = SimpleNamespace(read_bytes=read)
    transfer = asyncio.create_task(a.get_file("chat", "/file", "user"))
    await entered.wait()
    retirement = asyncio.create_task(retire())
    await _assert_blocked(retirement)
    resume.set()
    assert await transfer == b"safe"
    await retirement


async def test_shutdown_does_not_destroy_a_shared_session():
    a = _worker("a")
    a._snapshot_workers_shutdown = asyncio.Event()
    a._snapshot_idle_task = a._snapshot_gc_task = None
    a._pool = SimpleNamespace(shutdown=AsyncMock())
    a._jupyter_user_pool = SimpleNamespace(release=AsyncMock(), shutdown=AsyncMock())
    a._controller = SimpleNamespace(aclose=AsyncMock())
    a._destroy_sandbox = AsyncMock()
    sess = await a._get_or_create_session("chat", "user")
    await a.shutdown()
    assert await session_registry.lookup("chat") == sess.sandbox.id
    a._destroy_sandbox.assert_not_awaited()
