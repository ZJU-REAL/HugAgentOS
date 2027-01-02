"""Stall rules on the ReAct loop: when the model is told to change course, and how often."""

import asyncio
import json
from types import SimpleNamespace

import pytest
from agentscope.message import TextBlock, ToolResultState
from agentscope.tool._response import ToolResponse

from core.evolution.constants import (
    ACTION_CHANGE_STRATEGY,
    ACTION_NARROW_SCOPE,
    SIGNAL_NO_PROGRESS,
    SIGNAL_REPEATED_ACTIONS,
    SIGNAL_TOOL_ERROR_STREAK,
)
from core.evolution.profiles.agent_profile import InterventionRule
from core.evolution.profiles import stall_hook
from core.evolution.profiles.stall_hook import stall_hooks
from tests.orchestration.hook_support import make_adapter


class _Loop:
    """One agent run under the given (signal, threshold[, action]) rules."""

    def __init__(self, *rules):
        self._hook = make_adapter(
            *stall_hooks(
                [InterventionRule(s, n, *(a or [ACTION_CHANGE_STRATEGY])) for s, n, *a in rules]
            )
        )
        self._agent = SimpleNamespace(state=SimpleNamespace(context=[], reply_id="r1"))

    def call(self, name, tool_input, text=None, state=ToolResultState.SUCCESS):
        async def handler(**_kw):
            content = [TextBlock(type="text", text=text)] if text is not None else []
            yield ToolResponse(content=content, state=state)

        async def drive():
            tool_call = SimpleNamespace(name=name, input=tool_input)
            async for _ in self._hook.on_acting(self._agent, {"tool_call": tool_call}, handler):
                pass

        asyncio.run(drive())

    @property
    def reminders(self):
        texts = [
            block.get("text") if isinstance(block, dict) else getattr(block, "text", "")
            for msg in self._agent.state.context
            for block in getattr(msg, "content", None) or []
        ]
        return [text for text in texts if text and "system-reminder" in text]


def _bash(stdout, task):
    """A Bash result as the tool returns it: a fresh task id and timing every call."""
    return json.dumps(
        {
            "task_id": f"cmd_{task:032x}",
            "session_id": f"cmd_{task:032x}",
            "status": "exited",
            "exit_code": 0,
            "stdout": stdout,
            "stderr": "",
            "execution_time_ms": 100 + task,
            "error": "",
        }
    )


def test_repeating_the_same_call_is_pointed_out_at_growing_intervals():
    """Repeating one reminder each turn makes it noise the model learns to skip."""
    loop = _Loop((SIGNAL_REPEATED_ACTIONS, 2))
    for _ in range(8):
        loop.call("search_web", {"q": "同一个查询"}, "同样的结果")
    first, second = loop.reminders
    assert "换一条思路" in first
    # The model is told what it did, not which internal rule fired.
    assert "search_web" in first and "同样的结果" in first
    assert "repeated_actions" not in first
    assert "最近 2 次" in first and "最近 4 次" in second


@pytest.mark.parametrize(
    "calls",
    [
        pytest.param([(tool, {}, f"result {i}") for i, tool in enumerate("abab")], id="alternating"),
        pytest.param(
            [("status", {"job": "j1"}, f"{percent}%") for percent in (10, 40, 70, 100)],
            id="polling_a_changing_status",
        ),
    ],
)
def test_calls_whose_results_change_are_progress(calls):
    loop = _Loop((SIGNAL_REPEATED_ACTIONS, 2), (SIGNAL_NO_PROGRESS, 2))
    for call in calls:
        loop.call(*call)
    assert loop.reminders == []


def test_successful_commands_that_keep_printing_the_same_thing_are_no_progress():
    """The production loop: different edit scripts, exit code 0, the same length printed."""
    loop = _Loop(
        (SIGNAL_NO_PROGRESS, 2),
        (SIGNAL_REPEATED_ACTIONS, 3, ACTION_NARROW_SCOPE),
    )
    for task in range(40):
        loop.call("Bash", {"command": f"python3 edit_{task % 3}.py"}, _bash("964\n", task))
    reminders = loop.reminders
    assert "Bash 的输出始终是 `964`" in reminders[0]
    assert "直接交付" in reminders[0]
    # Told again as the stall goes on, with current numbers, but not on every call.
    assert 2 <= len(reminders) <= 6
    assert reminders[0] != reminders[-1]


def test_a_new_result_ends_the_stall_and_restarts_the_schedule():
    loop = _Loop((SIGNAL_NO_PROGRESS, 2))
    for task in range(3):
        loop.call("Bash", {"command": f"c{task}"}, _bash("964", task))
    assert len(loop.reminders) == 1
    for task in range(9, 13):
        loop.call("Bash", {"command": f"c{task}"}, _bash("298", task))
    assert len(loop.reminders) == 2 and "`298`" in loop.reminders[1]


def test_only_consecutive_tool_failures_trigger_an_intervention():
    loop = _Loop((SIGNAL_TOOL_ERROR_STREAK, 3))
    error, success = ToolResultState.ERROR, ToolResultState.SUCCESS
    for i, state in enumerate((error, error, success, error, error)):
        loop.call(f"tool{i}", {}, state=state)
    assert loop.reminders == []
    loop.call("tool5", {}, state=error)
    assert loop.reminders


def test_no_rules_means_no_behaviour_change():
    loop = _Loop()
    for _ in range(5):
        loop.call("search_web", {"q": "x"}, state=ToolResultState.ERROR)
    assert loop.reminders == []


@pytest.mark.parametrize(
    "text, normalized",
    [
        ("run 6f1c2f0e-1b7a-4c33-9d25-0a1b2c3d4e5f done", "run # done"),
        ("id CALL_0123456789abcdef0123 kept", "id # kept"),
        ("at 2026-12-31T08:09:10.5+08:00 and 2026-12-31", "at # and 2026-12-31"),
        ('{"b": 1, "a_id": "x", "t": "2026-12-31 08:09:10"}', '{"b": 1, "t": "#"}'),
        ("nothing volatile: 12-34, 0xff", "nothing volatile: 12-34, 0xff"),
    ],
)
def test_ids_and_times_do_not_make_two_results_differ(text, normalized):
    assert stall_hook._normalized(text) == normalized
