"""Credit assignment: whether to update at all, and which target is responsible."""

import pytest

from core.evolution.constants import (
    ASSET_MEMORY,
    ASSET_MODEL,
    ASSET_ONTOLOGY,
    ASSET_PROMPT,
    ASSET_SKILL,
    T_ORCHESTRATION,
)
from core.evolution.evidence import credit as C


def _assign(**features):
    features = {"outcome_verdict": "failed", "outcome_confidence": 0.9, **features}
    return C.assign_credit(C.CreditFeatures(**features))


@pytest.mark.parametrize(
    ("features", "target"),
    [
        # A missing document is fixed by adding the document, never by patching a skill.
        ({"kb_empty_result": True}, C.T_RETRIEVAL),
        ({"kb_empty_result": True, "skill_rejected_count": 3}, C.T_RETRIEVAL),
        ({"tool_schema_error": True}, C.T_ENVIRONMENT),
        ({"tool_5xx_count": 3}, C.T_ENVIRONMENT),
        ({"model_capability_miss": True}, ASSET_MODEL),
        ({"outcome_verdict": "success"}, C.T_NO_UPDATE),
        ({"outcome_confidence": 0.2}, C.T_NO_UPDATE),
    ],
)
def test_causes_outside_our_assets_never_yield_a_candidate(features, target):
    decision = _assign(**features)
    assert decision.selected == target
    assert decision.may_produce_candidate is False


@pytest.mark.parametrize(
    ("features", "target", "also"),
    [
        # Confounds are named rather than silently ignored.
        (
            {"memory_conflicts_current_request": True, "memory_injected": 3},
            ASSET_MEMORY,
            ASSET_PROMPT,
        ),
        (
            {"repeated_tool_subsequence": True, "skill_selected_count": 1},
            ASSET_SKILL,
            T_ORCHESTRATION,
        ),
        (
            {"loop_stagnation": True, "no_diff_iterations": 3, "step_order_suspect": True},
            T_ORCHESTRATION,
            None,
        ),
        ({"gate_denied_count": 4, "gate_false_positive_evidence": True}, ASSET_ONTOLOGY, None),
    ],
)
def test_clear_evidence_is_attributed_to_its_asset(features, target, also):
    decision = _assign(**features)
    assert decision.selected == target
    assert decision.may_produce_candidate is True
    assert also is None or also in decision.also_implicated


def test_tied_targets_are_refused_rather_than_forced():
    decision = _assign(repeated_tool_subsequence=True, loop_stagnation=False, step_order_suspect=True)
    assert decision.verdict == C.VERDICT_UNIDENTIFIABLE
    assert decision.selected == C.T_NO_UPDATE
    assert set(decision.also_implicated) == {ASSET_SKILL, T_ORCHESTRATION}
    assert decision.may_produce_candidate is False


@pytest.mark.parametrize(("evidence", "allowed"), [(0, False), (17, True)])
def test_an_aggregate_finding_obeys_the_same_evidence_floor(evidence, allowed):
    decision = C.aggregate_finding(
        target=T_ORCHESTRATION,
        explanation="chat 类任务的 17 条执行中，8 个工具一次都没被用过",
        confidence=C.confidence_from_evidence(evidence),
        evidence_count=evidence,
    )
    assert decision.explanation.startswith("chat 类任务")
    assert decision.may_produce_candidate is allowed
