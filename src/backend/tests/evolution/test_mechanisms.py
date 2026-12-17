"""GCE ticket 37 — multi-timescale activation limits."""

from datetime import datetime, timedelta, timezone


from core.evolution.cycle import timescales as TS
from core.evolution.constants import ASSET_MEMORY, ASSET_ONTOLOGY, ASSET_SKILL


# ── Multi-timescale (37) ─────────────────────────────────────────────────────


def _now():
    return datetime(2026, 7, 29, tzinfo=timezone.utc)


def test_cooldown_blocks_a_second_activation_in_the_same_layer():
    limiter = TS.RateLimiter()
    limiter.record_activation(ASSET_SKILL, now=_now())
    ok, reason = limiter.may_activate(ASSET_SKILL, now=_now() + timedelta(minutes=5))
    assert ok is False and reason.startswith("cooldown")


def test_memory_moves_far_faster_than_skills():
    limiter = TS.RateLimiter()
    limiter.record_activation(ASSET_MEMORY, now=_now())
    ok, _ = limiter.may_activate(ASSET_MEMORY, now=_now() + timedelta(minutes=5))
    assert ok is True


def test_a_fast_layer_waits_while_a_slower_one_is_in_flight():
    limiter = TS.RateLimiter()
    limiter.in_flight[ASSET_ONTOLOGY] = True
    ok, reason = limiter.may_activate(ASSET_MEMORY, now=_now())
    # Cross-layer amplification is how a memory tweak ends up rewriting the
    # domain model.
    assert ok is False and "slower_layer_in_flight" in reason


def test_a_slow_layer_is_not_blocked_by_a_faster_one():
    limiter = TS.RateLimiter()
    limiter.in_flight[ASSET_MEMORY] = True
    ok, _ = limiter.may_activate(ASSET_ONTOLOGY, now=_now())
    assert ok is True


def test_concurrent_activation_cap_is_enforced():
    limiter = TS.RateLimiter()
    ok, reason = limiter.may_activate(
        ASSET_MEMORY, now=_now(), concurrent_activations=3
    )
    assert ok is False and reason == "too_many_concurrent_activations"


def test_global_freeze_stops_every_layer():
    limiter = TS.RateLimiter()
    limiter.freeze()
    for layer in TS.LAYER_ORDER:
        ok, reason = limiter.may_activate(layer, now=_now())
        assert ok is False and reason == "globally_frozen"


def test_tenant_overrides_apply():
    limiter = TS.RateLimiter(tenant_overrides={"acme": {ASSET_SKILL: 1}})
    limiter.record_activation(ASSET_SKILL, now=_now())
    ok, _ = limiter.may_activate(
        ASSET_SKILL, now=_now() + timedelta(seconds=5), tenant="acme"
    )
    assert ok is True
