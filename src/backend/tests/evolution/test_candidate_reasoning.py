"""Tool convergence: "never used" is absence of evidence, so narrowing is bounded."""

import pytest

from core.evolution.constants import (
    SIGNAL_NO_PROGRESS,
    SIGNAL_REPEATED_ACTIONS,
    SIGNAL_TOOL_ERROR_STREAK,
)
from core.evolution.generators.orchestration_gen import converge_tools
from core.evolution.profiles.agent_profile import builtin_profile


@pytest.mark.parametrize(
    ("task_type", "episodes", "used", "dropped"),
    [
        pytest.param("finance", 400, 9, ["tool10", "tool11", "tool9"], id="modest_and_evidenced"),
        # "chat" is where every unclassified request lands.
        pytest.param("chat", 400, 9, None, id="catch_all_task_type"),
        pytest.param("finance", 20, 9, None, id="thin_corpus"),
        # Removing most of the toolbox is a different product, not a tuning step.
        pytest.param("finance", 400, 3, None, id="cut_too_large"),
    ],
)
def test_tool_narrowing_is_proposed_only_when_modest_and_well_evidenced(
    task_type, episodes, used, dropped
):
    offered = [f"tool{i}" for i in range(12)]
    views = [
        {
            "episode_id": f"e{i}",
            "task_type": task_type,
            "verdict": "success",
            "tool_sequence": offered[:used],
            "skills_opened": [],
        }
        for i in range(episodes)
    ]
    proposals = converge_tools(views, offered_tools={task_type: offered})
    assert [sorted(p.payload["dropped"]) for p in proposals] == ([dropped] if dropped else [])


def test_the_builtin_profile_can_intervene_on_the_react_loop():
    """These are the signals StallMonitor raises on the main axis."""
    observable = {SIGNAL_NO_PROGRESS, SIGNAL_REPEATED_ACTIONS, SIGNAL_TOOL_ERROR_STREAK}
    assert observable & {rule.signal for rule in builtin_profile().intervention_rules}
