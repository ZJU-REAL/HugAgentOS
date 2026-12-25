"""Multi-timescale activation limits."""

from datetime import datetime, timedelta, timezone

import pytest

from core.evolution.constants import ASSET_MEMORY, ASSET_ONTOLOGY, ASSET_SKILL
from core.evolution.cycle import timescales as TS

_NOW = datetime(2026, 7, 29, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    ("limits", "layer", "concurrent", "reason"),
    [
        pytest.param(
            {"last_activation": {ASSET_SKILL: _NOW}}, ASSET_SKILL, 0, "cooldown", id="cooldown"
        ),
        pytest.param(
            {"last_activation": {ASSET_MEMORY: _NOW}}, ASSET_MEMORY, 0, "", id="memory_is_faster"
        ),
        # Cross-layer amplification is how a memory tweak rewrites the domain model.
        pytest.param(
            {"in_flight": {ASSET_ONTOLOGY: True}},
            ASSET_MEMORY,
            0,
            "slower_layer_in_flight",
            id="fast_waits_for_slow",
        ),
        pytest.param(
            {"in_flight": {ASSET_MEMORY: True}}, ASSET_ONTOLOGY, 0, "", id="slow_ignores_fast"
        ),
        pytest.param({}, ASSET_MEMORY, 3, "too_many_concurrent_activations", id="concurrency_cap"),
        pytest.param({"frozen": True}, ASSET_MEMORY, 0, "globally_frozen", id="global_freeze"),
    ],
)
def test_activation_limits(limits, layer, concurrent, reason):
    limiter = TS.RateLimiter(**limits)
    ok, got = limiter.may_activate(
        layer, now=_NOW + timedelta(minutes=5), concurrent_activations=concurrent
    )
    assert ok is not bool(reason)
    assert reason in got
