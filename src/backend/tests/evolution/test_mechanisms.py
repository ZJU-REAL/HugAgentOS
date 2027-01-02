"""How often skills may go live for the fleet."""

from datetime import datetime, timedelta, timezone

import pytest
from core.evolution.release.policy import pace_refusal

_NOW = datetime(2026, 7, 29, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    ("state", "reason"),
    [
        pytest.param(
            {"last_activation": _NOW - timedelta(minutes=5)}, "cooldown:21300s", id="cooldown"
        ),
        pytest.param({"last_activation": _NOW - timedelta(hours=6)}, "", id="cooldown_over"),
        pytest.param({"in_flight": 3}, "too_many_concurrent_activations", id="concurrency_cap"),
        pytest.param({"frozen": True}, "globally_frozen", id="global_freeze"),
        pytest.param({}, "", id="free"),
    ],
)
def test_activation_limits(state, reason):
    limits = {"frozen": False, "last_activation": None, "in_flight": 0, **state}
    assert pace_refusal(**limits, now=_NOW) == reason
