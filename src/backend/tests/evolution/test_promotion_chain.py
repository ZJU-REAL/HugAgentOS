"""Pattern discovery, promotion to a skill, retirement and negative transfer."""

import pytest

from core.evolution.constants import (
    ACTION_LOWER_EXPOSURE,
    ACTION_RETIRE,
    ACTION_REWRITE,
    ACTION_ROLLBACK,
    PATTERN_REPEATED_FAILURE,
    PATTERN_SUCCESS_SUBSEQUENCE,
)
from core.evolution.cycle import patterns, promotion, retirement

_TOOLS = ["search", "verify", "chart", "export"]


def _episodes(n, *, verdict="success", objectives=("帮我生成一份本周的销售数据周报",), chat=None):
    return [
        {
            "episode_id": f"ep-{i}",
            "chat_id": chat or f"chat-{i}",
            "verdict": verdict,
            "tool_sequence": list(_TOOLS),
            "objective": objectives[i % len(objectives)],
        }
        for i in range(n)
    ]


def test_discovery_separates_successes_from_failures_and_ignores_one_offs():
    (success,) = [
        p
        for p in patterns.discover_patterns(_episodes(8))
        if p.kind == PATTERN_SUCCESS_SUBSEQUENCE
    ]
    assert (success.support, success.tool_sequence) == (8, _TOOLS)
    failures = patterns.discover_patterns(_episodes(7, verdict="failed"))
    assert PATTERN_REPEATED_FAILURE in {p.kind for p in failures}
    assert patterns.discover_patterns(_episodes(2)) == []


def _promote(support, episodes, *, rate=0.9, tools=_TOOLS, skill_credit=0.9, **kwargs):
    pattern = patterns.Pattern(
        kind=PATTERN_SUCCESS_SUBSEQUENCE,
        signature="→".join(tools),
        support=support,
        success_rate=rate,
        tool_sequence=list(tools),
        episode_ids=[f"ep-{i}" for i in range(support)],
    )
    return promotion.promote_tool_sequence_to_skill(
        pattern, episodes=episodes, skill_credit=skill_credit, **kwargs
    )


def test_recurring_pattern_is_compiled_into_a_skill_proposal():
    proposal = _promote(27, _episodes(27), skill_credit=0.81, workflow_credit=0.46)
    assert proposal.support == 27 and proposal.payload["intent"]
    # The personal cycle discovers at 3 and must be promoted at the same floor.
    assert _promote(3, _episodes(3), min_support=3).support == 3


_UNRELATED = (
    "帮我生成一份本周的销售数据周报",
    "把这份英文合同翻译成中文",
    "查一下明天上海到北京的航班",
    "写一首关于秋天的短诗",
    "统计仓库里还剩多少台服务器",
    "给新同事拟一封入职欢迎邮件",
)


@pytest.mark.parametrize(
    ("support", "episodes", "overrides"),
    [
        pytest.param(27, _episodes(27), {"rate": 0.4}, id="low_success_rate"),
        pytest.param(2, _episodes(2), {}, id="insufficient_support"),
        pytest.param(9, _episodes(9), {"tools": ["view_text_file"]}, id="single_call"),
        pytest.param(
            9, _episodes(9), {"tools": ["call_subagent", "view_text_file"]}, id="trivial_sequence"
        ),
        pytest.param(6, _episodes(6, objectives=_UNRELATED), {}, id="unrelated_requests"),
        pytest.param(6, _episodes(6, chat="chat-same"), {}, id="one_conversation"),
        pytest.param(6, _episodes(6, objectives=("",)), {}, id="no_request_text"),
        pytest.param(27, None, {}, id="no_supporting_views"),
        pytest.param(
            27,
            _episodes(27),
            {"skill_credit": 0.3, "workflow_credit": 0.8},
            id="orchestration_explains_it_better",
        ),
    ],
)
def test_promotion_is_refused(support, episodes, overrides):
    assert _promote(support, episodes, **overrides) is None


@pytest.mark.parametrize(
    ("usage", "action"),
    [
        # Never opened is a discovery problem, opened and ignored a content problem.
        pytest.param({"opens": 0, "success_rate": 0.0}, ACTION_LOWER_EXPOSURE, id="never_opened"),
        pytest.param({"follow_through": 0.1}, ACTION_REWRITE, id="opened_but_ignored"),
        pytest.param({"success_rate": 0.2}, ACTION_RETIRE, id="opened_and_failing"),
        pytest.param({}, None, id="healthy"),
        pytest.param(
            {"opens": 0, "success_rate": 0.0, "exposure_days": 2}, None, id="freshly_shipped"
        ),
        # A paired comparison already showed harm: does not wait for the exposure window.
        pytest.param({"uplift": -0.2, "exposure_days": 2}, ACTION_ROLLBACK, id="harmful"),
    ],
)
def test_retirement_action_follows_how_the_skill_is_used(usage, action):
    stats = {
        "offers": 40,
        "opens": 20,
        "success_rate": 0.9,
        "follow_through": 0.9,
        "exposure_days": 60,
        "uplift": None,
        **usage,
    }
    found = retirement.find_retirement_candidates({"evo-x": stats})
    assert [item["action"] for item in found] == ([action] if action else [])


def test_negative_transfer_reports_only_unrelated_measurable_drops():
    findings = retirement.detect_negative_transfer(
        asset_id="skill-weekly-report",
        related_task_types=["report_generation"],
        before={"report_generation": 0.9, "db_analysis": 0.85, "kb_qa": 0.80},
        # The targeted task is the release guardrail's job; kb_qa merely fluctuates;
        # new_task has no baseline.
        after={"report_generation": 0.5, "db_analysis": 0.71, "kb_qa": 0.79, "new_task": 0.1},
    )
    assert [f.task_type for f in findings] == ["db_analysis"]
    assert findings[0].delta < 0


def test_the_support_floor_belongs_to_the_caller():
    """Personal cycles run beside the fleet's: their lower floor must never reach it."""
    from core.evolution import constants

    three = _episodes(3)
    assert [p.support for p in patterns.discover_patterns(three, min_support=3)] == [3]
    assert patterns.discover_patterns(three) == [] and constants.MIN_SUPPORT == 5
