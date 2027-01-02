"""空闲池里只能有无主容器——有主的既不能递给别的会话，也不能当闲置销毁。

回归的是生产事故：部署重启后，认领把一台还绑在活跃会话上的容器收进了空闲队列，
整点一到回收器就把会话正在用的容器销毁了，``/workspace`` 里的产物一并没了。
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import core.workspace.sandbox.sessions.registry as session_registry
from core.workspace.sandbox.providers.opensandbox.capacity.user_pool import JupyterUserPool


async def _pool_holding(sandbox_id: str, *, bound: bool) -> JupyterUserPool:
    async def owner(sbx):
        return await session_registry.bound_session(sbx.id)

    pool = JupyterUserPool(
        factory=AsyncMock(return_value=SimpleNamespace(id="fresh")),
        destroy_fn=AsyncMock(),
        owner_fn=owner,
    )
    await pool.adopt("u1", SimpleNamespace(id=sandbox_id))
    if bound:
        # 在池里期间又被某个会话认领了回去
        await session_registry.remember("chat-1", sandbox_id)
    return pool


@pytest.mark.parametrize("bound", [True, False])
async def test_reaping_destroys_only_unowned_containers(bound):
    pool = await _pool_holding("sbx", bound=bound)
    await asyncio.sleep(0.02)
    assert await pool.reap_idle(ttl_s=0.001) == (0 if bound else 1)
    assert pool._destroy.await_count == (0 if bound else 1)


@pytest.mark.parametrize("bound,expected", [(True, "fresh"), (False, "sbx")])
async def test_acquire_does_not_hand_out_a_container_a_session_reclaimed(bound, expected):
    """两个会话共用一台容器就会互相看见对方的 /workspace——宁可新建。"""

    pool = await _pool_holding("sbx", bound=bound)
    assert (await pool.acquire("u1")).id == expected
    pool._destroy.assert_not_awaited()


async def test_a_stale_reverse_entry_is_ignored_without_read_side_effects(sandbox_session_store):
    """会话换了容器：旧容器重新算无主，读操作本身不改登记。"""

    await session_registry.remember("chat-1", "sbx-old")
    await session_registry.remember("chat-1", "sbx-new")
    assert await session_registry.bound_session("sbx-old") is None
    key = session_registry._REVERSE_KEY.format(sandbox_id="sbx-old")
    assert await sandbox_session_store.get(key) == "chat-1"
