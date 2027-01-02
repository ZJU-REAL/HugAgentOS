"""沙箱 session 锁的跨事件循环回归 —— 对应一次"批量作业跑一半沙箱被回收"的事故。

``asyncio.Lock`` 在首次 await 时绑定当时的循环，另一个循环再用就抛
``is bound to a different event loop``。沙箱保活的调用方吞掉了这个异常，保活静默失效，
沙箱被 idle reaper 回收，正在跑的作业连同 workspace 一起消失。
所以同一个 provider 实例，被两个不同事件循环取锁，都必须能正常 await。
"""

import asyncio

import pytest
from core.workspace.sandbox.providers.base import SessionLockMixin


class _Provider(SessionLockMixin):
    def __init__(self):
        self._init_session_locks()
        self.held = []  # the registry is weak: a dropped lock would hide a shared one


async def _contend(provider):
    """制造竞争：无竞争的 acquire 走快路径，不绑循环，复现不了事故。"""
    order = []

    async def worker(tag, hold):
        lock = await provider._get_session_lock("sbx_1")
        provider.held.append(lock)
        async with lock:
            order.append(tag)
            await asyncio.sleep(hold)
            order.append(tag)

    await asyncio.gather(worker("a", 0.02), worker("b", 0.0))
    return order


def test_each_event_loop_can_take_the_lock_and_is_serialized_by_it():
    provider = _Provider()
    # 第一个循环留着不关，两个循环的 id 才一定不同。
    first, second = asyncio.new_event_loop(), asyncio.new_event_loop()
    try:
        for loop in (first, second, first):
            assert loop.run_until_complete(_contend(provider)) == ["a", "a", "b", "b"]
    finally:
        first.close()
        second.close()


@pytest.mark.parametrize(
    "module_name,class_name",
    [("opensandbox", "OpenSandboxProvider"), ("cube", "CubeSandboxProvider")],
)
def test_providers_use_the_shared_session_locks(module_name, class_name):
    module = pytest.importorskip(f"core.workspace.sandbox.providers.{module_name}.provider")
    provider = getattr(module, class_name)
    assert provider._get_session_lock is SessionLockMixin._get_session_lock
