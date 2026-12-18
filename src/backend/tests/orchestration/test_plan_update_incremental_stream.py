"""stream_main 只转发工具体解析好的全量清单（结果 ``metadata["plan"]``），自己不再解析参数。

前端和 ``plan_update`` 事件的形状不变：每次推的都是整份清单。增量调用（advance / done /
start）的解析在工具体里完成；工具失败或结果里没有清单时，什么都不推、不落库。
"""

from __future__ import annotations

from types import SimpleNamespace

import core.chat.plan_progress as plan_progress
import pytest
from core.agent_runtime.main_state import MainTurn
from core.agent_runtime.stream_main import stream_main

PLAN = {"title": "做 PPT", "steps": [
    {"title": "读方案", "status": "completed"},
    {"title": "填内容页", "status": "in_progress"},
]}


def _turn(events):
    async def stream(_messages, _context, **_kwargs):
        for event in events:
            yield event

    turn = MainTurn(context={"chat_id": "chat_1"}, session_messages=[], user_message="做 PPT")
    turn.streaming_agent = SimpleNamespace(agent=SimpleNamespace(state=SimpleNamespace()), stream=stream)
    return turn


def _call(call_id, metadata, status="success"):
    return [
        ("tool_call", {"name": "update_plan", "id": call_id, "args": {"advance": True}}),
        ("tool_result", {"name": "update_plan", "id": call_id, "status": status, "metadata": metadata}),
    ]


@pytest.fixture()
def saved(monkeypatch):
    out = []
    monkeypatch.setattr(plan_progress, "save_plan_progress", lambda chat, plan: out.append((chat, plan)))
    return out


async def _drain(turn):
    return [event async for event in stream_main(turn)]


@pytest.mark.asyncio
async def test_resolved_plan_is_pushed_and_saved(saved):
    turn = _turn(_call("p1", {"plan": PLAN, "effect_id": "e1"}))
    out = await _drain(turn)

    assert [e for e in out if e["type"] == "plan_update"] == [{"type": "plan_update", **PLAN}]
    assert saved == [("chat_1", PLAN)]
    assert turn.last_plan == PLAN
    assert not any(e.get("tool_name") == "update_plan" for e in out)


@pytest.mark.asyncio
async def test_failed_call_or_missing_plan_pushes_nothing(saved):
    turn = _turn(_call("p1", {"plan": PLAN}, status="error") + _call("p2", {"effect_id": "e2"}))
    out = await _drain(turn)

    assert not any(e["type"] == "plan_update" for e in out)
    assert saved == [] and turn.last_plan is None


@pytest.mark.asyncio
async def test_wrap_up_result_is_remembered_for_the_turn_end_fallback(saved):
    events = [
        ("tool_call", {"name": "wrap_up", "id": "w1", "args": {"not_done": [2]}}),
        ("tool_result", {"name": "wrap_up", "id": "w1", "status": "success", "metadata": {"plan": PLAN}}),
    ]
    turn = _turn(_call("p1", {"plan": PLAN}) + events)
    await _drain(turn)
    assert turn.plan_wrapped_up is True

    turn = _turn(events + _call("p2", {"plan": PLAN}))
    await _drain(turn)
    assert turn.plan_wrapped_up is False
