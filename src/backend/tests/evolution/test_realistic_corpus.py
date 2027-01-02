"""The ordering-rule path against evidence shaped like real traffic: no two tool sets alike."""

import pytest
from core.capabilities.skills.skill_spec import load_skill_from_str
from core.evolution.cycle import ordering
from core.evolution.cycle.candidates import records as candidate_records
from core.evolution.evidence.credit import assign_credit
from core.evolution.release import skill_document

_SHAPES = [
    ["verify", "query", "chart"],
    ["verify", "query", "risk"],
    ["verify", "query", "export"],
    ["verify", "query", "chart", "export"],
    ["verify", "query", "risk", "export"],
]


@pytest.fixture
def rules():
    return ordering.extract_ordering_constraints(
        [
            {
                "episode_id": f"ep-{i}",
                "verdict": "success",
                "task_type": "finance" if i % 2 else "industry_report",
                "tool_sequence": shape,
            }
            for i, shape in enumerate(_SHAPES)
        ]
    )


def test_uncovered_rules_yield_a_candidate_without_duplicating_a_sequence_skill(rules):
    orphans = candidate_records.uncovered_constraints(rules, [])
    decision = assign_credit(candidate_records.features_for_ordering_rules(orphans))
    assert decision.may_produce_candidate and decision.selected == "skill"

    covered = {"verify", "query", "chart", "export"}
    remaining = candidate_records.uncovered_constraints(rules, [_SHAPES[3]])
    assert all(not {c.before, c.after} <= covered for c in remaining)


def test_thin_evidence_still_resolves_to_no_update():
    thin = [ordering.OrderingConstraint(before="a", after="b", support=0, contexts=0)]
    decision = assign_credit(candidate_records.features_for_ordering_rules(thin))
    assert decision.may_produce_candidate is False


def test_rules_only_skill_renders_parseable_markdown_carrying_the_rules(rules):
    constraints = [rule.to_dict() for rule in rules]
    tools = skill_document.tools_from_constraints(constraints)
    assert tools.index("verify") < tools.index("query")
    content = skill_document.skill_markdown(
        skill_id="evo-abc123def456",
        label=skill_document.skill_label(tools, rules_only=True),
        description=skill_document.skill_description(tools, constraints, rules_only=True),
        tools=tools,
        evidence=len(_SHAPES),
        constraints=constraints,
        rationale="5 条成功执行中顺序稳定成立",
        rules_only=True,
    )
    spec = load_skill_from_str(content, "evo-abc123def456")
    assert spec.id == "evo-abc123def456" and spec.description
    assert "先 `verify` 再 `query`" in content
    assert "已在 finance、industry_report 类任务中验证" in content


def test_a_contradicted_rule_is_withheld_visibly():
    """Measurement showed the model cannot route on task type, so the rule is not shipped."""
    section = skill_document.ordering_rules_section(
        [
            {
                "before": "verify",
                "after": "query",
                "support": 6,
                "contexts": 2,
                "validated_in": ["finance"],
                "contradicted_in": ["trap"],
            }
        ]
    )
    assert "先 `verify` 再 `query`" not in section
    assert "已扣留" in section and "trap" in section
