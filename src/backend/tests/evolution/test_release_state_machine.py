"""GCE tickets 17 / 18 / 19 — release state machine, canary, guardrails."""

import pytest

from core.evolution.constants import (
    ACTIVE,
    CANARY,
    DRAFT,
    REPLAY_PASSED,
    RETIRED,
    ROLLED_BACK,
    SHADOW,
    TERMINAL_STAGES,
)
from core.evolution.cycle import release as R


# ── State machine ────────────────────────────────────────────────────────────


def test_the_happy_path_is_legal_end_to_end():
    chain = [DRAFT, REPLAY_PASSED, SHADOW, CANARY, ACTIVE, RETIRED]
    for current, target in zip(chain, chain[1:]):
        assert R.is_legal_transition(current, target)


def test_draft_cannot_jump_straight_to_active():
    assert R.is_legal_transition(DRAFT, ACTIVE) is False
    with pytest.raises(R.ReleaseError) as e:
        R.assert_transition(DRAFT, ACTIVE)
    assert e.value.code == "illegal_transition"


def test_shadow_cannot_skip_canary():
    assert R.is_legal_transition(SHADOW, ACTIVE) is False


def test_terminal_stages_have_no_exits():
    for stage in TERMINAL_STAGES:
        assert R.TRANSITIONS[stage] == ()


def test_rollback_is_reachable_from_every_live_stage():
    for stage in (SHADOW, CANARY, ACTIVE):
        assert R.is_legal_transition(stage, ROLLED_BACK)


def test_a_rolled_back_release_cannot_be_resurrected():
    for target in (ACTIVE, CANARY, SHADOW):
        assert R.is_legal_transition(ROLLED_BACK, target) is False


# ── Verification gates & separation of duties ────────────────────────────────


@pytest.mark.parametrize(
    ("current", "target", "risk", "verified", "proposer", "approver", "expected_ok", "reason_tokens"),
    [
        pytest.param(CANARY, ACTIVE, "high", ["replay", "shadow"], "distiller", "admin", False, ("missing_verification", "canary"), id="high_risk_requires_full_chain"),
        pytest.param(REPLAY_PASSED, CANARY, "medium", ["replay"], "distiller", "admin", False, ("shadow",), id="canary_requires_shadow"),
        pytest.param(CANARY, ACTIVE, "low", [], "p", "a", False, ("replay",), id="low_risk_requires_replay"),
        pytest.param(CANARY, ACTIVE, "high", ["replay", "shadow", "canary", "human_approval"], "distiller", "admin", True, (), id="fully_verified_may_go_active"),
        pytest.param(CANARY, ACTIVE, "low", ["replay"], "skill_distiller", "skill_distiller", False, ("self_approval_forbidden",), id="self_approval_forbidden"),
        pytest.param(CANARY, ACTIVE, "low", ["replay"], "p", None, False, ("approval_required",), id="approval_required"),
    ],
)
def test_promotion_gates_and_separation_of_duties(
    current, target, risk, verified, proposer, approver, expected_ok, reason_tokens
):
    ok, reason = R.can_promote(
        current_stage=current,
        target_stage=target,
        risk_tier=risk,
        completed_verification=verified,
        proposer=proposer,
        approver=approver,
    )
    assert ok is expected_ok
    if expected_ok:
        assert reason == ""
    elif len(reason_tokens) == 1 and reason_tokens[0] in {"self_approval_forbidden", "approval_required"}:
        assert reason == reason_tokens[0]
    else:
        for token in reason_tokens:
            assert token in reason


# ── Canary bucketing ─────────────────────────────────────────────────────────


def test_bucketing_is_stable_for_a_subject_within_a_release():
    args = dict(release_id="rel-1", subject_id="user-42", traffic_percent=25)
    first = R.in_canary_bucket(**args)
    assert all(R.in_canary_bucket(**args) is first for _ in range(50))


def test_bucketing_differs_across_releases_for_the_same_subject():
    assignments = {
        R.in_canary_bucket(release_id=f"rel-{i}", subject_id="user-42", traffic_percent=50)
        for i in range(30)
    }
    assert assignments == {True, False}


def test_traffic_percentage_is_approximately_honoured():
    hits = sum(R.in_canary_bucket(release_id="rel-1", subject_id=f"u{i}", traffic_percent=25) for i in range(2000))
    assert 0.20 <= hits / 2000 <= 0.30


def test_zero_and_full_traffic_are_absolute():
    assert R.in_canary_bucket(release_id="r", subject_id="u", traffic_percent=0) is False
    assert R.in_canary_bucket(release_id="r", subject_id="u", traffic_percent=100) is True


def test_missing_subject_never_enters_the_bucket():
    assert R.in_canary_bucket(release_id="r", subject_id="", traffic_percent=99) is False


def test_ramp_steps_start_small():
    assert [R.next_traffic(v) for v in (0, 5, 25, 100)] == [5, 25, 100, 100]


# ── Guardrails ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("observed", "thresholds", "expected_metrics"),
    [
        pytest.param({"failure_rate": 0.12, "p95_latency_ms": 900}, {"failure_rate": 0.05, "p95_latency_ms": 2000}, ["failure_rate"], id="higher_is_worse"),
        pytest.param({"success_rate": 0.55}, {"success_rate": 0.80}, ["success_rate"], id="lower_is_worse"),
        pytest.param({"vibes": 3.0}, {"vibes": 1.0}, [], id="unknown_metrics_ignored"),
    ],
)
def test_guardrail_evaluation(observed, thresholds, expected_metrics):
    assert [b.metric for b in R.evaluate_guardrails(observed, thresholds)] == expected_metrics


def test_metric_direction_is_not_inferred():
    assert R.evaluate_guardrails({"success_rate": 0.99}, {"success_rate": 0.80}) == []
    assert R.evaluate_guardrails({"failure_rate": 0.001}, {"failure_rate": 0.05}) == []


@pytest.mark.parametrize(
    ("breaches", "expected"),
    [
        pytest.param(R.evaluate_guardrails({"safety_violations": 1}, {"safety_violations": 0}), True, id="single_breach_triggers"),
        pytest.param([], False, id="no_breach_no_rollback"),
    ],
)
def test_should_auto_rollback(breaches, expected):
    assert R.should_auto_rollback(breaches) is expected


def test_breach_serialises_enough_to_diagnose():
    payload = R.evaluate_guardrails({"denial_rate": 0.4}, {"denial_rate": 0.1}, window="5m")[0].to_dict()
    assert (payload["observed"], payload["threshold"], payload["window"]) == (0.4, 0.1, "5m")
