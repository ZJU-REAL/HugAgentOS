"""Context-scoped ordering rules: valid where observed, never guessed elsewhere."""

import pytest

from core.evolution.cycle import ordering
from core.evolution.cycle.promotion_types import OrderingConstraint


def _episodes(count, task_type, tools, verdict="success"):
    return [{"verdict": verdict, "task_type": task_type, "tool_sequence": tools}] * count


def _rule(episodes, before, after, **kwargs):
    constraints = ordering.extract_ordering_constraints(episodes, **kwargs)
    return next((c for c in constraints if (c.before, c.after) == (before, after)), None)


def test_a_rule_contradicted_elsewhere_is_scoped_rather_than_discarded():
    episodes = (
        _episodes(8, "industry_report", ["verify", "query", "chart"])
        + _episodes(6, "finance", ["verify", "query", "risk_score"])
        + _episodes(4, "trap", ["query", "verify", "export"])
    )
    rule = _rule(episodes, "verify", "query")
    assert set(rule.validated_in) == {"industry_report", "finance"}
    assert "trap" in rule.contradicted_in
    tools = ["verify", "query"]
    assert rule.applies_to(tools, "finance") is True
    assert rule.applies_to(tools, "trap") is False
    # A rule with a known exception is not extrapolated.
    assert rule.applies_to(tools, "never_seen_before") is False


def test_an_uncontradicted_rule_does_extend_to_unseen_contexts():
    episodes = [e for i in range(3) for e in _episodes(3, f"type-{i}", ["a", "b", "c"])]
    rule = _rule(episodes, "a", "b", min_contexts=1)
    assert rule.contradicted_in == ()
    assert rule.applies_to(["a", "b"], "brand_new_type") is True


@pytest.mark.parametrize(
    "episodes",
    [
        # Majority-voting a pair that flips within one task type would break the minority.
        pytest.param(
            _episodes(6, "mixed", ["a", "b"]) + _episodes(6, "mixed", ["b", "a"]), id="flips"
        ),
        pytest.param(_episodes(20, "t", ["a", "b"], verdict="failed"), id="failed_episodes"),
    ],
)
def test_unreliable_evidence_yields_no_rule(episodes):
    assert ordering.extract_ordering_constraints(episodes, min_contexts=1) == []


def test_constraints_reorder_only_what_they_constrain():
    rule = OrderingConstraint(before="verify", after="query", support=9, contexts=2)
    ordered = ordering.apply_ordering_constraints(["query", "chart", "verify", "export"], [rule])
    assert ordered.index("verify") < ordered.index("query")
    assert ordered.index("chart") < ordered.index("export")
