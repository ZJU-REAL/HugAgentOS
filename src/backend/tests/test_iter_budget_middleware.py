"""Iteration-budget policy: remind near the limit, force text on the final round."""

from types import SimpleNamespace

import pytest
from core.agent.context.additions.reasoning_hooks import IterationBudgetHook
from core.agent.loop.hooks.context_hook_adapter import append_hook_context
from core.evolution.profiles import agent_profile
from core.evolution.profiles.agent_profile import UNBOUNDED_REACT_TURNS
from core.foundation.harness.hooks import HookStage, Invocation


def _patch(policy, max_iters, cur_iter, reply_id="r1", tool_choice=None):
    runtime = {"max_iters": max_iters, "cur_iter": cur_iter, "reply_id": reply_id}
    return policy(
        Invocation.create(
            run_id="budget-test",
            stage=HookStage.TRANSFORM_CONTEXT,
            operation_name="agent_reasoning",
            data={"runtime": runtime, "context_items": [], "tool_choice": tool_choice},
        )
    ).patch


@pytest.mark.parametrize(
    "max_iters, cur_iter, reminder, forced",
    [
        (10, 5, None, False),
        (10, 8, "还剩 2 轮", False),
        (10, 9, "不要再调用任何工具", True),
        (1, 0, None, False),
        (3, 2, None, False),
    ],
)
def test_reminder_and_forced_text_by_round(max_iters, cur_iter, reminder, forced):
    patch = _patch(IterationBudgetHook(), max_iters, cur_iter)
    items = patch.get("context_items", ())
    assert len(items) == (reminder is not None)
    assert reminder is None or reminder in str(items[0])
    assert ("tool_choice" in patch) is forced
    if forced:
        assert patch["tool_choice"]["mode"] == "none"


def test_reminds_once_per_round_and_again_in_a_new_round_or_reply():
    policy = IterationBudgetHook()
    assert "context_items" in _patch(policy, 10, 8)
    assert "context_items" not in _patch(policy, 10, 8)
    assert "context_items" in _patch(policy, 10, 9)
    assert "context_items" in _patch(policy, 10, 9, reply_id="r2")


def test_reminder_reaches_the_agent_context():
    agent = SimpleNamespace(state=SimpleNamespace(context=[]))
    append_hook_context(agent, SimpleNamespace(data=_patch(IterationBudgetHook(), 10, 8)))
    (message,) = agent.state.context
    assert "system-reminder" in message.content[0].text and "还剩 2 轮" in message.content[0].text


def test_forced_text_yields_to_an_explicit_choice_and_the_kill_switch(monkeypatch):
    assert "tool_choice" not in _patch(IterationBudgetHook(), 10, 9, tool_choice={"mode": "auto"})
    monkeypatch.setenv("CHAT_FINAL_ITER_FORCE_TEXT", "false")
    assert "tool_choice" not in _patch(IterationBudgetHook(), 10, 9)


def test_unbounded_profile_is_valid_and_bad_bounds_are_not():
    unbounded = agent_profile.builtin_profile()
    assert unbounded.max_react_turns == UNBOUNDED_REACT_TURNS
    ok, problems = agent_profile.validate_profile(unbounded)
    assert ok, problems

    fenced = agent_profile.builtin_profile()
    fenced.max_react_turns = 1  # below MIN_REACT_TURNS, and not the 0 sentinel
    ok, problems = agent_profile.validate_profile(fenced)
    assert ok is False
    assert any("最大轮数" in p for p in problems)
