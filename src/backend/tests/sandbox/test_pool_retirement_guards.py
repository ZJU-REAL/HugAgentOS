"""Pool delivery and retirement never touch containers another worker has adopted."""

import asyncio
import time
from collections import deque
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

import core.sandbox.sessions.registry as session_registry
from core.sandbox.providers.opensandbox.pool import SandboxPool
from core.sandbox.providers.opensandbox.provider import OpenSandboxProvider
from core.sandbox.providers.opensandbox.user_pool import _JupyterUserPool

KEYS = {"general": "jupyter", "user": "user"}
both_pools = pytest.mark.parametrize("kind", KEYS)


def make_pool(kind, *idle, factory=None, owner=None, liveness=None):
    options = dict(destroy_fn=AsyncMock(), owner_fn=owner, liveness_fn=liveness)
    factory = factory or AsyncMock(return_value=SimpleNamespace(id="fresh"))
    if kind == "user":
        pool = _JupyterUserPool(factory=factory, **options)
        pool._idle["user"] = deque((box, time.monotonic()) for box in idle)
    else:
        pool = SandboxPool(jupyter_min_idle=0, jupyter_factory=factory, **options)
        pool._buckets["jupyter"].idle.extend(idle)
    return pool


def worker():
    return OpenSandboxProvider.__new__(OpenSandboxProvider)


def sandbox(kill=None):
    return SimpleNamespace(id="box", kill=kill or AsyncMock(), close=AsyncMock())


TRACK_KEY = session_registry._TRACK_KEY.format(sandbox_id="box")


def test_sweep_rechecks_ownership_after_the_probe():
    foreign = False

    async def owner(_):
        return "another-worker" if foreign else None

    async def probe(_):
        nonlocal foreign
        foreign = True
        return False

    pool = make_pool("general", sandbox(), owner=owner, liveness=probe)
    asyncio.run(pool.sweep_and_refill())
    assert not pool._buckets["jupyter"].idle
    pool._destroy.assert_not_awaited()


@both_pools
def test_shutdown_discards_foreign_idle_handles_without_destroying_them(kind):
    pool = make_pool(kind, sandbox(), owner=AsyncMock(return_value="another-worker"))
    asyncio.run(pool.shutdown())
    pool._destroy.assert_not_awaited()


@pytest.mark.parametrize("alive", [True, False])
@both_pools
def test_expired_tracking_during_probe_cannot_deliver_another_workers_container(
    kind, alive, sandbox_session_store
):
    a, b = worker(), worker()

    async def probe(_):
        # Expiry lets a newly started worker legitimately adopt the same handle.
        await sandbox_session_store.drop(TRACK_KEY)
        assert await b._track_sandbox("box")
        return alive

    pool = make_pool(kind, sandbox(), owner=a._pooled_sandbox_owner, liveness=probe)
    assert asyncio.run(pool.acquire(KEYS[kind])).id == "fresh"
    pool._destroy.assert_not_awaited()


async def test_untracked_pool_handle_is_atomically_claimed_before_delivery():
    a, b = worker(), worker()

    assert await a._pooled_sandbox_owner(sandbox()) is None
    assert await session_registry.tracked_owner("box") == a._tracking_owner_token()
    assert not await b._track_sandbox("box")


@both_pools
async def test_cancelled_acquisition_returns_capacity(kind):
    entered = asyncio.Event()

    async def factory(*args):
        entered.set()
        await asyncio.Event().wait()

    pool = make_pool(kind, factory=factory)
    task = asyncio.create_task(pool.acquire(KEYS[kind]))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert pool.stats()[KEYS[kind]]["in_flight"] == 0


@pytest.mark.parametrize(
    "kind,branch",
    [
        ("general", "owner"),
        ("general", "dead"),
        ("user", "owner"),
        ("user", "dead"),
        ("user", "closed"),
    ],
)
async def test_cancelled_early_return_does_not_release_another_active_reservation(
    kind, branch, monkeypatch
):
    async def create(_):
        pool._closed = True
        return sandbox()

    pool = make_pool(
        kind,
        *([] if branch == "closed" else [sandbox()]),
        factory=create,
        owner=AsyncMock(return_value="another-worker" if branch == "owner" else None),
        liveness=AsyncMock(return_value=False),
    )
    if kind == "general":
        pool._buckets["jupyter"].in_flight = 1
    else:
        pool._in_flight["user"] = 1
    original = type(pool)._unreserve

    entered, resume = asyncio.Event(), asyncio.Event()

    async def paused(self, argument):
        entered.set()
        await resume.wait()
        await original(self, argument)

    monkeypatch.setattr(type(pool), "_unreserve", paused)
    task = asyncio.create_task(pool.acquire(KEYS[kind]))
    await entered.wait()
    task.cancel()
    await asyncio.sleep(0)
    resume.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert pool.stats()[KEYS[kind]]["in_flight"] == 1


def test_tracking_is_refreshed_before_waiting_for_shared_session_claim(monkeypatch):
    value = worker()
    value._sessions = {"chat": SimpleNamespace(sandbox=SimpleNamespace(id="bound"))}
    value._get_session_lock = AsyncMock(return_value=asyncio.Lock())
    value._refresh_tracking = AsyncMock()
    value._release_session = AsyncMock()

    @asynccontextmanager
    async def claim(_):
        value._refresh_tracking.assert_awaited()
        yield

    monkeypatch.setattr(session_registry, "claim", claim)
    asyncio.run(value._reconcile_sessions())
    value._release_session.assert_awaited_once()


@pytest.mark.parametrize("tracked_by", ["original-worker", "replacement-worker"])
def test_retirement_only_destroys_the_expected_tracking_generation(tracked_by):
    box = sandbox()

    async def scenario():
        assert await session_registry.track("box", tracked_by)
        # An unrelated chat claim held by the caller must not authorize destruction.
        async with session_registry.claim("retired-chat"):
            await worker()._destroy_sandbox(box, expected_owner="original-worker")
        return await session_registry.tracked_owner("box")

    replaced = tracked_by == "replacement-worker"
    assert asyncio.run(scenario()) == (tracked_by if replaced else None)
    assert box.kill.await_count == (0 if replaced else 1)
    box.close.assert_awaited_once()


@pytest.mark.parametrize("expected_owner", [None, "original-worker"])
async def test_retiring_worker_cannot_remove_the_destruction_lease(expected_owner):
    value = worker()
    original_owner = expected_owner or value._tracking_owner_token()
    adopted = []

    async def kill():
        # The original worker concurrently reconciles its now-detached session.
        await session_registry.untrack("box", original_owner)
        adopted.append(await session_registry.track("box", "new-worker"))

    assert await session_registry.track("box", original_owner)
    await value._destroy_sandbox(sandbox(kill), expected_owner=expected_owner)
    assert await session_registry.tracked_owner("box") is None
    assert adopted == [False]


async def test_destruction_guard_renews_long_controller_calls(monkeypatch, sandbox_session_store):
    monkeypatch.setattr(session_registry, "_LOCK_RENEW_INTERVAL_S", 0.001)
    original = sandbox_session_store.compare_exchange

    renewals = asyncio.Semaphore(0)

    async def exchange(key, expected, token, *, ttl):
        if key == TRACK_KEY:
            renewals.release()
        return await original(key, expected, token, ttl=ttl)

    monkeypatch.setattr(sandbox_session_store, "compare_exchange", exchange)
    async with session_registry.destruction_guard("box") as allowed:
        assert allowed
        for _ in range(2):
            await asyncio.wait_for(renewals.acquire(), timeout=1)
    assert await session_registry.tracked_owner("box") is None


@pytest.mark.parametrize(
    "guard,key,message",
    [
        (session_registry.destruction_guard, TRACK_KEY, "destruction lease lost"),
        (session_registry.claim, session_registry._LOCK_KEY.format(session_id="box"), "claim lost"),
    ],
)
async def test_lost_lease_interrupts_its_holder_and_preserves_the_new_owner(
    monkeypatch, sandbox_session_store, guard, key, message
):
    monkeypatch.setattr(session_registry, "_LOCK_RENEW_INTERVAL_S", 0.001)

    async def lose(candidate, expected, token, *, ttl):
        await sandbox_session_store.drop(key)
        await sandbox_session_store.put(key, "adopter", ttl=ttl)
        return False

    monkeypatch.setattr(sandbox_session_store, "compare_exchange", lose)

    with pytest.raises(RuntimeError, match=message):
        async with asyncio.timeout(1), guard("box"):
            await asyncio.Event().wait()
    assert await sandbox_session_store.get(key) == "adopter"


@pytest.mark.parametrize("failure", ["cancelled", "timeout"])
async def test_uncertain_controller_delete_retains_its_bounded_destruction_fence(failure):
    value = worker()

    entered = asyncio.Event()

    async def kill():
        entered.set()
        if failure == "timeout":
            raise httpx.ReadTimeout("delete may already be running")
        await asyncio.Event().wait()

    box = sandbox(kill)
    original_owner = value._tracking_owner_token()
    assert await session_registry.track("box", original_owner)
    task = asyncio.create_task(value._destroy_sandbox(box))
    await entered.wait()
    if failure == "cancelled":
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        await task
    retained = await session_registry.tracked_owner("box")
    assert retained and retained != original_owner
    assert not await session_registry.track("box", "adopter")
    box.close.assert_awaited_once()
