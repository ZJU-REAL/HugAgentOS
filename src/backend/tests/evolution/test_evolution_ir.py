"""Evolution IR: the invariant gate, change identity and verification per risk tier."""

import pytest

from core.evolution import ir as IR
from core.evolution.constants import RISK_HIGH, RISK_LOW, RISK_MEDIUM

_CREDIT = {"may_produce_candidate": True, "selected": "skill", "confidence": 0.9}


def _ir(**overrides):
    values = {
        "target_kind": "skill",
        "target_asset_id": "industry-report",
        "base_version": "v1",
        "operation": "patch",
        "rollback": IR.Rollback(version_id="v1", triggers=["success -3pp"]),
        **overrides,
    }
    return IR.EvolutionIR(**values)


@pytest.mark.parametrize(
    ("overrides", "context", "code"),
    [
        ({"target_kind": "whatever"}, {}, "unknown_kind"),
        ({"operation": "delete_everything"}, {}, "operation_not_allowed"),
        # Arbitrary self-modifying code is the one capability refused outright.
        ({"target_kind": "workflow", "operation": "edit_source"}, {}, "operation_not_allowed"),
        ({"target_kind": "workflow", "operation": "exec"}, {}, "operation_not_allowed"),
        (
            {"requested_tools": ["read", "write", "bash"]},
            {"base_tools": ["read", "write"]},
            "tool_escalation",
        ),
        # Learned in one tenant must not silently generalise.
        (
            {"scope": {"level": "global"}},
            {"allowed_scopes": ["user", "workspace"]},
            "scope_escalation",
        ),
        ({}, {"credit_decision": None}, "missing_credit"),
        (
            {},
            {"credit_decision": {**_CREDIT, "may_produce_candidate": False}},
            "credit_forbids_candidate",
        ),
        ({"rollback": IR.Rollback()}, {}, "missing_rollback"),
        ({"risk_tier": "trivial"}, {}, "bad_risk_tier"),
        ({"target_kind": "ontology", "operation": "activate"}, {}, "ontology_self_activation"),
        (
            {
                "target_kind": "ontology",
                "operation": "constraint",
                "changes": [{"concept": "不存在的概念"}],
            },
            {"known_concepts": ["企业主体", "风险报告"]},
            "dangling_concept",
        ),
    ],
)
def test_invariant_violations_are_rejected(overrides, context, code):
    with pytest.raises(IR.InvariantViolation) as e:
        IR.validate_ir(_ir(**overrides), **{"credit_decision": _CREDIT, **context})
    assert e.value.code == code


@pytest.mark.parametrize("operation", ["route", "dag", "budget", "reviewer", "rollback"])
def test_declarative_workflow_operations_and_narrower_tools_are_allowed(operation):
    ir = _ir(target_kind="workflow", operation=operation, requested_tools=["read"])
    IR.validate_ir(ir, base_tools=["read", "write"], credit_decision=_CREDIT)


def test_checksum_identifies_the_change_not_its_evidence():
    """Otherwise every nightly cycle files the same proposal again."""
    change = [{"path": "steps.order", "before": 3, "after": 1}]
    first = _ir(changes=change, evidence_refs=["ep1"], hypothesis="从 15 条执行中观察到")
    again = _ir(changes=change, evidence_refs=["ep2"], hypothesis="从 16 条执行中观察到")
    again.created_at = "2099-01-01T00:00:00+00:00"
    assert first.change_checksum() == again.change_checksum()
    other = _ir(changes=[{"path": "steps.order", "before": 3, "after": 2}])
    assert other.change_checksum() != first.change_checksum()


def test_risk_tier_determines_minimum_verification():
    # Low risk still requires replay — nothing ships purely on a model's opinion.
    assert IR.required_verification(RISK_LOW) == ("replay",)
    assert IR.required_verification(RISK_MEDIUM) == ("replay", "shadow")
    strictest = ("replay", "shadow", "canary", "human_approval")
    assert IR.required_verification(RISK_HIGH) == strictest
    assert IR.required_verification("nonsense") == strictest
