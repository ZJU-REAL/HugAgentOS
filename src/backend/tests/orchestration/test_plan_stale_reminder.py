"""计划栏长期不动时，harness 软提醒一次；但绝不能变成每几轮就催。"""

import json
from types import SimpleNamespace

import pytest
from core.agent.context.additions.workspace_hooks import PlanStaleHook, PlanStartHook
from core.agent.loop.hooks.context_hook_adapter import append_hook_context, context_tool_calls
from core.foundation.harness.hooks import HookStage, Invocation
from tests.clock_support import FakeClock

_PLAN_REMINDER_INTERVAL = PlanStaleHook().interval


def _fake_agent():
    return SimpleNamespace(state=SimpleNamespace(user_message_text="把这批问答记录做成 PPT", context=[]))


def _block(name, block_id, payload):
    return {"type": "tool_call", "name": name, "id": block_id, "input": payload}


def _tool_call_msg(*blocks):
    return {"content": list(blocks)}


def _remind(policy, agent):
    decision = policy(Invocation.create(run_id="plan-test", stage=HookStage.TRANSFORM_CONTEXT,
        operation_name="agent_reasoning",
        data={"tool_calls": context_tool_calls(agent.state.context), "context_items": []}))
    append_hook_context(agent, SimpleNamespace(data=decision.patch))


def _plan(*statuses: str) -> dict:
    return {
        "title": "问答记录做成 PPT",
        "steps": [{"title": f"第 {i} 步", "status": s} for i, s in enumerate(statuses, start=1)],
    }


def _plan_call(agent, call_id: str, plan: dict, *, as_json: bool = False) -> None:
    payload = json.dumps(plan, ensure_ascii=False) if as_json else plan
    agent.state.context.append(_tool_call_msg(_block("update_plan", call_id, payload)))


def _reminders(agent) -> list[str]:
    out: list[str] = []
    for m in agent.state.context:
        content = getattr(m, "content", None)
        if isinstance(content, list) and content:
            text = getattr(content[0], "text", "")
            if "<system-reminder>" in text:
                out.append(text)
    return out


def _spin(mw: PlanStaleHook, agent, rounds: int) -> None:
    for _ in range(rounds):
        _remind(mw, agent)


@pytest.mark.parametrize(
    ("calls", "rounds", "expected_count", "expected_substrings"),
    [
        pytest.param(
            [("bash", "t1", {"command": "ls"}, False)],
            _PLAN_REMINDER_INTERVAL + 5, 0, (),
            id="no_plan_never_reminds",
        ),
        pytest.param(
            [("update_plan", "call_1", _plan("completed", "in_progress", "pending", "pending", "pending"), False)],
            1 + _PLAN_REMINDER_INTERVAL, 1, ("1/5", "update_plan", "第 2 步", "in_progress"),
            id="stale_plan_reminds_with_current_checklist",
        ),
        pytest.param(
            [("update_plan", "call_1", _plan("in_progress", "pending"), False)],
            _PLAN_REMINDER_INTERVAL, 0, (),
            id="not_yet_stale_stays_quiet",
        ),
        pytest.param(
            [("update_plan", "call_1", _plan("completed", "completed"), False)],
            _PLAN_REMINDER_INTERVAL + 5, 0, (),
            id="finished_plan_is_left_alone",
        ),
        pytest.param(
            [("update_plan", "call_1", _plan("in_progress", "pending"), True)],
            1 + _PLAN_REMINDER_INTERVAL, 1, (),
            id="json_string_args_are_parsed",
        ),
        pytest.param(
            [
                ("update_plan", "call_1", _plan("in_progress", "pending", "pending", "pending"), False),
                ("update_plan", "call_2", {"advance": True}, False),
                ("update_plan", "call_3", {"done": [2], "start": 4}, True),
                ("update_plan", "call_4", {"start": 99}, False),
            ],
            1 + _PLAN_REMINDER_INTERVAL, 1, ("2/4", "4. [in_progress] 第 4 步", "3. [pending] 第 3 步"),
            id="incremental_calls_are_replayed_into_the_checklist",
        ),
        pytest.param(
            [
                ("update_plan", "call_1", _plan("completed", "in_progress"), False),
                ("update_plan", "call_2", {"advance": True}, False),
            ],
            _PLAN_REMINDER_INTERVAL + 5, 0, (),
            id="advancing_through_the_last_step_ends_the_reminders",
        ),
        pytest.param(
            [
                ("update_plan", "call_1", _plan("in_progress", "pending", "pending"), False),
                ("wrap_up", "call_2", {}, False),
            ],
            _PLAN_REMINDER_INTERVAL + 5, 0, (),
            id="wrap_up_ends_the_reminders",
        ),
    ],
)
def test_plan_stale_reminder_scenarios(calls, rounds, expected_count, expected_substrings):
    mw, agent = PlanStaleHook(), _fake_agent()
    for tool_name, call_id, payload, as_json in calls:
        if tool_name == "update_plan":
            _plan_call(agent, call_id, payload, as_json=as_json)
        else:
            agent.state.context.append(_tool_call_msg(_block(tool_name, call_id, payload)))
    _spin(mw, agent, rounds)
    rem = _reminders(agent)
    assert len(rem) == expected_count
    for sub in expected_substrings:
        assert sub in rem[0]


# ── 还没建计划的一次性提醒 ──────────────────────────────────────────────────


def _tool_done(hook, name, call_id):
    hook.observe_tool(
        Invocation.create(
            run_id="plan-test",
            stage=HookStage.AFTER_TOOL,
            operation_name=name,
            data={"tool_result": {}, "metadata": {"tool_call_id": call_id}},
        )
    )


def _fresh_start_hook():
    clock = FakeClock(1000.0)
    hook = PlanStartHook(clock=clock.time)
    hook.reset(Invocation.create(run_id="plan-test", stage=HookStage.BEFORE_RUN, operation_name="agent_reply", data={}))
    return hook, clock


def _start_reminders(agent):
    return [r for r in _reminders(agent) if "建计划清单" in r]


def test_start_reminder_after_three_tool_calls_only_once():
    hook, _clock = _fresh_start_hook()
    agent = _fake_agent()
    for i in range(2):
        _tool_done(hook, "bash", f"t{i}")
    _tool_done(hook, "bash", "t1")  # 同一次调用的重复事件不算两次
    _remind(hook, agent)
    assert _start_reminders(agent) == []
    _tool_done(hook, "bash", "t2")
    _remind(hook, agent)
    _tool_done(hook, "bash", "t3")
    _remind(hook, agent)
    rem = _start_reminders(agent)
    assert len(rem) == 1
    assert "update_plan" in rem[0] and "不要单独调用" in rem[0] and "不要向用户提起" in rem[0]


@pytest.mark.parametrize(
    ("plan_in_context", "advance_sec"),
    [
        pytest.param(False, 120, id="skipped_once_plan_tool_observed"),
        pytest.param(True, 0, id="defers_to_unfinished_plan_in_context"),
    ],
)
def test_start_reminder_suppressed_when_plan_present(plan_in_context, advance_sec):
    hook, clock = _fresh_start_hook()
    agent = _fake_agent()
    if plan_in_context:
        _plan_call(agent, "call_1", _plan("in_progress", "pending"))
    else:
        _tool_done(hook, "update_plan", "p1")
    for i in range(5):
        _tool_done(hook, "bash", f"t{i}")
    if advance_sec:
        clock.advance(advance_sec)
    _remind(hook, agent)
    assert _reminders(agent) == []
