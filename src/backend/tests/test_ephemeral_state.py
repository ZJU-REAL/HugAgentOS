"""Redis and in-process ephemeral state must behave identically: callers (mutexes,
budgets, one-shot handoffs) get either one from deployment config."""

import fakeredis.aioredis
import pytest

from core.foundation.infra.ephemeral import LocalEphemeralState, RedisEphemeralState
from tests.clock_support import FAKEREDIS_CLOCK_MODULE, FakeClock

pytestmark = pytest.mark.asyncio


@pytest.fixture
def clock(monkeypatch):
    """Both backends judge TTLs by this clock, so a lapse needs no real wait."""
    return FakeClock().install(monkeypatch, "core.foundation.infra.ephemeral", FAKEREDIS_CLOCK_MODULE)


@pytest.fixture(params=["local", "redis"])
def state(request, monkeypatch):
    if request.param == "local":
        return LocalEphemeralState()
    client = fakeredis.aioredis.FakeRedis(decode_responses=True, protocol=2)
    monkeypatch.setattr("core.foundation.infra.ephemeral.get_redis", lambda **_kwargs: client)
    monkeypatch.setattr("core.foundation.infra.ephemeral.redis_configured", lambda: True)
    return RedisEphemeralState()


async def test_take_reads_once_and_drop_tolerates_missing(state):
    """One-shot handoffs (login tickets, steer notes) must not be redeemable twice."""
    await state.put("ticket", "payload", ttl=60)
    assert await state.get("ticket") == "payload"
    assert await state.take("ticket") == "payload"
    assert await state.take("ticket") is None
    await state.put("a", "1", ttl=60)
    await state.drop("a", "never-existed")
    assert await state.get("a") is None


async def test_bump_accumulates_fractions_both_ways(state):
    """The daily cost budget adds USD amounts, not whole units."""
    assert await state.bump("cost", ttl=60) == 1.0
    assert await state.bump("cost", 0.25, ttl=60) == pytest.approx(1.25)
    assert await state.bump("cost", -1, ttl=60) == pytest.approx(0.25)
    assert float(await state.get("cost")) == pytest.approx(0.25)


async def test_hold_is_owner_exclusive_until_it_lapses(state, clock):
    assert await state.hold("role", "worker-a", ttl=60) is True
    assert await state.hold("role", "worker-b", ttl=60) is False
    # Renewing is the same call; the loser must not have extended or stolen it.
    assert await state.hold("role", "worker-a", ttl=1) is True
    clock.advance(1.05)
    assert await state.hold("role", "worker-b", ttl=60) is True
    assert await state.hold("role", "worker-a", ttl=60) is False


async def test_claim_is_exclusive_until_dropped_or_expired(state, clock):
    """A lapsed lock must become claimable again, or a crashed holder wedges it."""
    assert await state.claim("lock", ttl=60) is True
    assert await state.claim("lock", ttl=60) is False
    await state.drop("lock")
    assert await state.claim("lock", ttl=1) is True
    await state.put("short", "x", ttl=1)
    clock.advance(1.1)
    assert await state.get("short") is None
    assert await state.claim("lock", ttl=60) is True


async def test_non_positive_ttl_is_rejected_the_same_way(state):
    """Redis refuses these outright; the in-process map must not quietly accept them."""
    for write in (
        lambda: state.put("k", "v", ttl=0),
        lambda: state.bump("k", ttl=-1),
        lambda: state.claim("k", ttl=0),
    ):
        with pytest.raises(ValueError, match="positive"):
            await write()


async def test_release_checks_owner_and_allows_immediate_reacquisition(state):
    assert await state.hold("desktop", "first", ttl=60)
    assert not await state.release("desktop", "other")
    assert await state.get("desktop") == "first"
    assert await state.release("desktop", "first")
    assert await state.hold("desktop", "second", ttl=60)
    assert not await state.release("desktop", "first")
    assert await state.get("desktop") == "second"


async def test_guarded_mutation_is_all_or_nothing(state):
    await state.put("lease", "owner", ttl=60)
    assert await state.mutate_if({"lease": "owner"}, {"forward": "sandbox", "reverse": "chat"}, ttl=60)
    assert (await state.get("forward"), await state.get("reverse")) == ("sandbox", "chat")
    # An old lease holder neither writes nor deletes anything.
    assert not await state.mutate_if({"lease": "old"}, {"new": "wrong"}, remove=("forward",), ttl=60)
    assert (await state.get("new"), await state.get("forward")) == (None, "sandbox")
    assert await state.mutate_if(
        {"lease": "owner", "forward": "sandbox"}, {}, remove=("forward", "reverse"), ttl=60
    )
    assert (await state.get("forward"), await state.get("reverse")) == (None, None)


async def test_get_many_returns_only_live_entries(state, clock):
    await state.put("a", "1", ttl=5)
    await state.put("b", "2", ttl=500)
    assert await state.get_many(["a", "b", "missing"]) == {"a": "1", "b": "2"}
    assert await state.get_many([]) == {}
    clock.advance(10)
    assert await state.get_many(["a", "b"]) == {"b": "2"}
