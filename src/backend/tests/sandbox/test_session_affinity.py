"""一个会话只能有一个沙箱容器，不管这一轮落在哪个 worker 上。

回归的是多进程化带进来的事故：会话到容器的绑定只存在进程内字典里，相邻两轮被分到
不同 worker 时各建各的容器，用户看到的是 ``/workspace`` 跨轮随机跳。这里用两个 provider
实例当两个 worker，它们共享 :mod:`core.workspace.sandbox.sessions.registry`。
"""

from __future__ import annotations

from tests.sandbox.provider_test_support import fake_sandbox_manager, patch_open_settings

import asyncio
import json
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import core.workspace.sandbox.providers.opensandbox.models as session_mod_models
import core.workspace.sandbox.sessions.registry as session_registry
from core.workspace.sandbox.providers.opensandbox.provider import OpenSandboxProvider
from core.workspace.sandbox.errors import SandboxNotFoundError


@pytest.fixture(autouse=True)
def _sandbox_settings(monkeypatch):
    values = SimpleNamespace(opensandbox_snapshot_enabled=False, idle_ttl_s=3600)
    settings = SimpleNamespace(sandbox=values)
    patch_open_settings(monkeypatch, settings)
    monkeypatch.setattr("core.foundation.config.settings.settings", settings)


async def _age(store, session_id, seconds):
    """把这条登记的"最后使用时间"往前拨，模拟闲置。"""
    key = session_registry._KEY.format(session_id=session_id)
    entry = json.loads(await store.get(key))
    entry["active_at"] -= seconds
    await store.put(key, json.dumps(entry), ttl=7200)


class _FakeSandbox:
    """容器句柄。不在 ``registry`` 里的容器 ``connect`` 会失败，模拟它已经没了。"""

    registry: dict[str, "_FakeSandbox"] = {}

    def __init__(self, sandbox_id: str):
        self.id = sandbox_id
        _FakeSandbox.registry[sandbox_id] = self


@pytest.fixture(autouse=True)
def _fake_opensandbox(monkeypatch):
    _FakeSandbox.registry.clear()

    async def connect(sandbox_id, **kwargs):
        sbx = _FakeSandbox.registry.get(sandbox_id)
        if sbx is None:
            raise SandboxNotFoundError(f"sandbox {sandbox_id} not found")
        return sbx

    module = SimpleNamespace(
        Sandbox=SimpleNamespace(connect=connect), SandboxManager=fake_sandbox_manager()
    )
    monkeypatch.setitem(sys.modules, "opensandbox", module)
    yield
    _FakeSandbox.registry.clear()


def _worker(name: str):
    """一个 worker：自己的会话表、自己的池，共享登记。"""
    worker = OpenSandboxProvider.__new__(OpenSandboxProvider)
    worker._sessions = {}
    worker._session_locks = {}
    worker._registry_lock = threading.Lock()

    async def get_session_lock(session_id):
        key = (id(asyncio.get_running_loop()), session_id)
        lock = worker._session_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            worker._session_locks[key] = lock
        return lock

    worker._get_session_lock = get_session_lock
    worker._maybe_schedule_renew = lambda session_id, sess: None
    worker._make_config = lambda: SimpleNamespace(get_base_url=lambda: "http://controller", headers={})
    worker._renew = AsyncMock()
    worker._repoint_execd_direct = AsyncMock(return_value=None)
    worker.created = []

    async def create_session_for(session_id, user_id=None):
        sandbox_id = f"{name}-sbx-{len(worker.created) + 1}"
        worker.created.append(sandbox_id)
        return session_mod_models.SandboxSessionRecord(
            sandbox=_FakeSandbox(sandbox_id),
            user_id=user_id,
            pool_source="user",
            last_renew_ts=time.monotonic(),
            last_active_ts=time.monotonic(),
        )

    worker._create_session_for = create_session_for
    return worker


async def test_many_rounds_bouncing_between_workers_stay_on_one_container():
    """来回跳十轮也只有一个容器——这是"产物散在两台"的直接回归。"""
    a, b = _worker("a"), _worker("b")
    for worker in (a, b) * 5:
        sess = await worker._get_or_create_session("chat-1", user_id="u1")
        assert sess.sandbox.id == "a-sbx-1"
    assert (a.created, b.created) == (["a-sbx-1"], [])
    # 接管来的容器不属于本进程任何一个池，销毁时必须直接销毁
    assert sess.pool_source == "attached"
    b._renew.assert_awaited_once()


@pytest.mark.parametrize("missing_at", ["connect", "renew"])
async def test_a_dead_binding_is_replaced_rather_than_reused(missing_at):
    """登记指向的容器已经没了：新建一个并改登记，不是连上去报错。"""
    worker = _worker("b")
    if missing_at == "renew":
        _FakeSandbox("expired")
        worker._renew.side_effect = SandboxNotFoundError("Sandbox not found")
    await session_registry.remember("chat-1", "expired")
    sess = await worker._get_or_create_session("chat-1", user_id="u1")
    assert sess.sandbox.id == "b-sbx-1"
    assert await session_registry.lookup("chat-1") == "b-sbx-1"


async def test_transient_renewal_failure_does_not_replace_a_healthy_container():
    worker = _worker("transient")
    _FakeSandbox("healthy")
    worker._renew.side_effect = TimeoutError("management API timed out")
    with pytest.raises(TimeoutError):
        await worker._attach_session("healthy", "u1")
    assert not worker.created


async def test_destroying_a_session_clears_the_binding(provider_database):
    """容器销毁后登记必须撤掉，否则下一轮会连一个不存在的容器。"""
    a = _worker("a")
    a._jupyter_user_pool = SimpleNamespace(release=AsyncMock())
    a._wipe_workspace = AsyncMock(return_value=True)
    sess = await a._get_or_create_session("chat-1", user_id="u1")
    await a._destroy_session("chat-1", sess)
    assert await session_registry.lookup("chat-1") is None


async def test_forget_does_not_clear_a_binding_that_moved_on():
    """撤销登记只认自己那一个容器，不能抹掉别人刚建的绑定。"""
    await session_registry.remember("chat-1", "sbx-new")
    await session_registry.forget("chat-1", "sbx-old")
    assert await session_registry.lookup("chat-1") == "sbx-new"


async def test_a_worker_does_not_reclaim_a_session_another_worker_is_using(provider_database):
    """空闲回收按全局活跃时间判断：B 刚用过，A 不能把容器快照掉销毁。"""
    a, b = _worker("a"), _worker("b")
    a._controller = SimpleNamespace(take_snapshot=AsyncMock(return_value="snap-1"))
    await a._get_or_create_session("chat-1", user_id="u1")
    # A 这边看起来闲了很久，但 B 刚刚服务过这个会话
    a._sessions["chat-1"].last_active_ts = time.monotonic() - 7200
    await b._get_or_create_session("chat-1", user_id="u1")
    await a._snapshot_idle_sessions_once()
    await asyncio.sleep(0)
    a._controller.take_snapshot.assert_not_awaited()
    assert await session_registry.lookup("chat-1") is not None


async def test_an_unreadable_registry_stops_reclamation_rather_than_guessing(monkeypatch):
    """登记读不到时按「还在用」处理：拿不准就别销毁别人的容器。"""
    unreachable = SimpleNamespace(get=AsyncMock(side_effect=RuntimeError("store unreachable")))
    monkeypatch.setattr(session_registry, "get_ephemeral_state", lambda: unreachable)
    assert await session_registry.in_use_elsewhere("chat-1", 3600) is True
