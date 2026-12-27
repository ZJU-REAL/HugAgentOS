"""Release state machine, promotion gates, canary bucketing and guardrails."""

import pytest

from core.evolution.constants import (
    ACTIVE,
    CANARY,
    DRAFT,
    REJECTED,
    REPLAY_PASSED,
    RETIRED,
    ROLLED_BACK,
    SHADOW,
)
from core.evolution.cycle import release as R

_STAGES = (DRAFT, REPLAY_PASSED, SHADOW, CANARY, ACTIVE, RETIRED, REJECTED, ROLLED_BACK)


def test_only_the_declared_stage_transitions_are_legal():
    legal = {(a, b) for a in _STAGES for b in _STAGES if R.is_legal_transition(a, b)}
    assert legal == {
        (DRAFT, REPLAY_PASSED),
        (DRAFT, REJECTED),
        (REPLAY_PASSED, SHADOW),
        (REPLAY_PASSED, CANARY),
        (REPLAY_PASSED, REJECTED),
        (SHADOW, CANARY),
        (SHADOW, REJECTED),
        (SHADOW, ROLLED_BACK),
        (CANARY, ACTIVE),
        (CANARY, REJECTED),
        (CANARY, ROLLED_BACK),
        (ACTIVE, RETIRED),
        (ACTIVE, ROLLED_BACK),
        (RETIRED, ROLLED_BACK),  # undoing a retirement
    }
    with pytest.raises(R.ReleaseError) as e:
        R.assert_transition(DRAFT, ACTIVE)
    assert e.value.code == "illegal_transition"


_FULL_CHAIN = ["replay", "shadow", "canary", "human_approval"]


@pytest.mark.parametrize(
    ("current", "target", "risk", "verified", "approver", "expected"),
    [
        pytest.param(
            CANARY,
            ACTIVE,
            "high",
            ["replay", "shadow"],
            "admin",
            "missing_verification:canary,human_approval",
            id="high_risk_requires_full_chain",
        ),
        pytest.param(
            REPLAY_PASSED,
            CANARY,
            "medium",
            ["replay"],
            "admin",
            "missing_verification:shadow",
            id="canary_requires_shadow",
        ),
        pytest.param(
            CANARY, ACTIVE, "low", [], "admin", "missing_verification:replay", id="low_needs_replay"
        ),
        pytest.param(CANARY, ACTIVE, "high", _FULL_CHAIN, "admin", "", id="fully_verified"),
        pytest.param(
            CANARY,
            ACTIVE,
            "low",
            _FULL_CHAIN,
            "skill_distiller",
            "self_approval_forbidden",
            id="self_approval_forbidden",
        ),
        pytest.param(
            CANARY, ACTIVE, "low", _FULL_CHAIN, None, "approval_required", id="approval_required"
        ),
    ],
)
def test_promotion_gates_and_separation_of_duties(
    current, target, risk, verified, approver, expected
):
    ok, reason = R.can_promote(
        current_stage=current,
        target_stage=target,
        risk_tier=risk,
        completed_verification=verified,
        proposer="skill_distiller",
        approver=approver,
    )
    assert (ok, reason) == (not expected, expected)


def _bucket(subject="user-42", percent=25, release="rel-1"):
    return R.in_canary_bucket(release_id=release, subject_id=subject, traffic_percent=percent)


def test_canary_bucketing_is_stable_per_release_and_honours_the_percentage():
    assert len({_bucket() for _ in range(50)}) == 1
    assert {_bucket(percent=50, release=f"rel-{i}") for i in range(30)} == {True, False}
    assert 0.20 <= sum(_bucket(subject=f"u{i}") for i in range(2000)) / 2000 <= 0.30
    assert _bucket(percent=0) is False and _bucket(percent=100) is True
    assert _bucket(subject="", percent=99) is False


def test_ramp_steps_start_small():
    assert [R.next_traffic(v) for v in (0, 5, 25, 100)] == [5, 25, 100, 100]


@pytest.mark.parametrize(
    ("metric", "observed", "threshold", "breached"),
    [
        ("failure_rate", 0.12, 0.05, True),
        ("failure_rate", 0.001, 0.05, False),
        ("success_rate", 0.55, 0.80, True),
        ("success_rate", 0.99, 0.80, False),
        ("vibes", 3.0, 1.0, False),
    ],
)
def test_guardrail_breach_triggers_rollback(metric, observed, threshold, breached):
    breaches = R.evaluate_guardrails({metric: observed}, {metric: threshold}, window="5m")
    assert R.should_auto_rollback(breaches) is breached
    # What was observed, against what, over which window: enough to diagnose the rollback.
    expected = {"metric": metric, "observed": observed, "threshold": threshold, "window": "5m"}
    assert [b.to_dict() for b in breaches] == ([expected] if breached else [])
