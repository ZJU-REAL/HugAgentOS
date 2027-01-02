"""多进程下，哪些启动工作只能发生一次（背景见 core/foundation/infra/concurrency/leader.py）。"""

from __future__ import annotations

import asyncio

import pytest
from core.foundation.infra.concurrency import leader
from core.foundation.infra.ephemeral import LocalEphemeralState
from tests.clock_support import FakeClock


@pytest.fixture()
def shared_store(monkeypatch):
    """一个被所有 "进程" 共用的 TTL keyspace，替代部署里的 Redis。"""
    store = LocalEphemeralState()
    monkeypatch.setattr(leader, "get_ephemeral_state", lambda: store)
    monkeypatch.setattr(leader, "resolved_workers", lambda: 4)
    return store


@pytest.mark.asyncio
async def test_a_lapsed_lease_moves_the_role_to_the_next_process(shared_store, monkeypatch):
    clock = FakeClock().install(monkeypatch, "core.foundation.infra.ephemeral")
    holder = leader.Leadership("backend", lease_seconds=1)
    successor = leader.Leadership("backend", lease_seconds=1)
    assert await holder._hold() is True
    assert await successor._hold() is False

    clock.advance(1.05)  # 持有者不再续租 == 进程没了

    assert await successor._hold() is True
    assert await holder._hold() is False


@pytest.mark.asyncio
async def test_a_boot_step_runs_once_and_the_others_wait_for_it(shared_store):
    ran = []
    released = asyncio.Event()

    async def step():
        ran.append("x")
        await released.wait()

    winner = asyncio.create_task(leader.run_once("seed", step, timeout=5))
    await asyncio.sleep(0.01)
    waiter = asyncio.create_task(leader.run_once("seed", step, timeout=5))
    await asyncio.sleep(0.01)

    assert ran == ["x"], "第二个进程不该重复执行"
    assert not waiter.done(), "第二个进程应当在等第一个做完"

    released.set()
    await asyncio.wait_for(asyncio.gather(winner, waiter), timeout=5)
    assert ran == ["x"]


@pytest.mark.asyncio
async def test_a_single_process_deployment_coordinates_with_nothing(monkeypatch):
    """单进程时不引入任何共享存储依赖——桌面端没有 Redis，Redis 短暂不可用时也要能起。"""
    monkeypatch.setattr(leader, "resolved_workers", lambda: 1)

    def explode():
        raise AssertionError("单进程部署不该去碰共享存储")

    monkeypatch.setattr(leader, "get_ephemeral_state", explode)

    assert await leader.Leadership("backend")._hold() is True
    ran = []
    await leader.run_once("seed", _recorder(ran))
    assert ran == ["x"]


async def _noop() -> None:
    return None


def _recorder(sink):
    async def step() -> None:
        sink.append("x")

    return step

async def test_shutdown_cannot_delete_successor_lease(shared_store):
    holder = leader.Leadership("shutdown")
    holder.start(on_elected=_noop, on_deposed=_noop)
    await asyncio.sleep(0.01)
    await shared_store.drop(holder._key)
    successor = leader.Leadership("shutdown")
    assert await successor._hold()
    await holder.stop()
    assert await shared_store.get(successor._key) == successor._token


async def test_shutdown_stops_work_before_releasing_role(shared_store):
    observed = []
    holder = leader.Leadership("ordered")
    async def stopped():
        observed.append(await shared_store.get(holder._key))
    holder.start(on_elected=_noop, on_deposed=stopped)
    await asyncio.sleep(0.01)
    await holder.stop()
    assert observed == [holder._token]
    assert await leader.Leadership("ordered")._hold() is True


async def test_failed_gate_cannot_admit_other_workers(shared_store):
    async def fail():
        raise ValueError("required initialization failed")
    with pytest.raises(Exception):
        await leader.run_once("failure", fail)
    with pytest.raises(Exception):
        await leader.run_once("failure", _noop)


async def test_renewal_uncertainty_deposes_work(shared_store, monkeypatch):
    stopped = asyncio.Event()
    holder = leader.Leadership("failure", lease_seconds=1)
    holder.start(on_elected=_noop, on_deposed=_recorder_event(stopped))
    await asyncio.sleep(0.02)
    async def failed(*args, **kwargs):
        raise ConnectionError("Redis lost")
    monkeypatch.setattr(shared_store, "compare_exchange", failed)
    await asyncio.wait_for(stopped.wait(), 1)
    await holder.stop()


def _recorder_event(event):
    async def record():
        event.set()
    return record
