"""用户取消一轮对话后，已产出的半截回答必须留在库里（刷新页面还看得到）。"""

from __future__ import annotations

import asyncio
import contextlib
from types import SimpleNamespace

import core.agent.turn.main_turn as runner
import core.chat.worker.launch as admission
import core.runs.events.subscription as subscription
import core.runs.ownership as ownership
from core.runs import control
import core.runs.tasks as tasks
import pytest
from core.chat.compaction.history import normalize_rows
from core.foundation.db.models import ChatMessage, ChatRun
from core.runs import constants as run_constants
from tests.orchestration.conftest import chat_run_env as cancel_env, start_test_run  # noqa: F401


async def _start(workflow, monkeypatch, ready: asyncio.Event):
    monkeypatch.setattr(runner, "astream_chat_workflow", workflow)
    run = await start_test_run(admission)
    await asyncio.wait_for(ready.wait(), timeout=2)
    return run


async def _await_worker(worker) -> None:
    with contextlib.suppress(asyncio.CancelledError, asyncio.TimeoutError):
        await asyncio.wait_for(worker, timeout=3)


async def _start_and_cancel(workflow, monkeypatch, ready: asyncio.Event):
    run = await _start(workflow, monkeypatch, ready)
    worker = tasks.process_state().active_runs[run.run_id]
    assert await control.cancel_run(run.run_id, user_id="user-1") is True
    await _await_worker(worker)
    return run


def _assistant_rows(sessions):
    with sessions() as db:
        return (
            db.query(ChatMessage)
            .filter(ChatMessage.chat_id == "chat-1", ChatMessage.role == "assistant")
            .all()
        )


@pytest.mark.asyncio
async def test_user_cancel_persists_partial_answer(chat_run_env, monkeypatch):
    sessions = chat_run_env
    streamed = asyncio.Event()

    async def half_written_workflow(**_kwargs):
        yield {"type": "ai_message", "delta": "已经写了一半"}
        yield {"type": "tool_call", "tool_name": "bash", "tool_id": "call-1", "tool_args": {"command": "sleep 100"}}
        yield {"type": "thinking", "delta": "再想想"}
        streamed.set()
        await asyncio.Event().wait()

    run = await _start_and_cancel(half_written_workflow, monkeypatch, streamed)

    with sessions() as db:
        assert db.get(ChatRun, run.run_id).status == "cancelled"
    stored = _assistant_rows(sessions)
    assert len(stored) == 1
    assert stored[0].message_id == run.message_id
    assert "已经写了一半" in stored[0].content and "再想想" not in stored[0].content
    assert stored[0].thinking == [{"content": "再想想"}]
    segments = stored[0].extra_data["segments"]
    assert [s["type"] for s in segments] == ["text", "tool", "thinking"]
    assert segments[0]["text"] == "已经写了一半" and segments[2]["index"] == 0
    assert stored[0].extra_data["cancelled"] is True
    assert [(tc["tool_name"], tc["status"]) for tc in stored[0].tool_calls] == [("bash", "interrupted")]


@pytest.mark.asyncio
async def test_user_cancel_before_any_output_persists_nothing(chat_run_env, monkeypatch):
    entered = asyncio.Event()

    async def silent_workflow(**_kwargs):
        entered.set()
        await asyncio.Event().wait()
        yield {"type": "meta"}

    await _start_and_cancel(silent_workflow, monkeypatch, entered)
    assert _assistant_rows(chat_run_env) == []


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        pytest.param(
            [
                SimpleNamespace(role="user", content="帮我查一下", extra_data={}, tool_calls=None),
                SimpleNamespace(role="assistant", content="我先看看", extra_data={"cancelled": True}, tool_calls=None),
            ],
            [
                {"role": "user", "content": "帮我查一下"},
                {"role": "assistant", "content": [{"type": "text", "text": "我先看看\n\n[本轮回答被用户中断]"}]},
            ],
            id="cancelled_turn_marked",
        ),
        pytest.param(
            [SimpleNamespace(role="assistant", content="查完了", extra_data={}, tool_calls=None)],
            [{"role": "assistant", "content": [{"type": "text", "text": "查完了"}]}],
            id="normal_turn_unmarked",
        ),
    ],
)
def test_replayed_context_interruption_marker(rows, expected):
    assert normalize_rows(rows) == expected


@pytest.mark.asyncio
async def test_fenced_by_user_cancel_still_persists_partial(chat_run_env, monkeypatch):
    sessions = chat_run_env
    monkeypatch.setattr(run_constants, "RUN_LEASE_HEARTBEAT_SEC", 0.01)
    streamed = asyncio.Event()

    async def half_written_workflow(**_kwargs):
        yield {"type": "ai_message", "delta": "围栏前写了一半"}
        streamed.set()
        await asyncio.Event().wait()

    run = await _start(half_written_workflow, monkeypatch, streamed)
    worker = tasks.process_state().active_runs[run.run_id]
    assert ownership.journal().cancel(run.run_id, reason="user cancelled") is True
    await _await_worker(worker)

    stored = _assistant_rows(sessions)
    assert len(stored) == 1
    assert "围栏前写了一半" in stored[0].content
    assert stored[0].extra_data["cancelled"] is True


def test_fenced_by_takeover_stays_silent(chat_run_env):
    with chat_run_env() as db:
        db.add(ChatRun(
            run_id="run-live", chat_id="chat-1", user_id="user-1",
            message_id="msg-live", request_payload={"message": "hi"}, status="running",
        ))
        db.commit()

    assert ownership.cancelled_by_user("run-live") is False
    assert ownership.cancelled_by_user("run-missing") is False


@pytest.mark.asyncio
@pytest.mark.parametrize("heartbeats", [True, False])
async def test_first_response_timeout_ends_silent_run(chat_run_env, monkeypatch, heartbeats):
    monkeypatch.setattr(run_constants, "FIRST_RESPONSE_TIMEOUT_SEC", 0.1)
    entered, closed = asyncio.Event(), asyncio.Event()

    async def silent_workflow(**_kwargs):
        entered.set()
        try:
            yield {"type": "thinking", "message": "正在分析您的问题..."}
            if not heartbeats:
                await asyncio.Event().wait()
            while True:
                yield {"type": "heartbeat"}
                yield {"type": "ai_message", "delta": ""}
                await asyncio.sleep(0.01)
        finally:
            closed.set()

    run = await _start(silent_workflow, monkeypatch, entered)
    worker = tasks.process_state().active_runs[run.run_id]
    try:
        await asyncio.wait_for(asyncio.shield(worker), timeout=1)
        assert closed.is_set()
        assert control.get_run(run.run_id).status == "failed"
        events = [event async for event in subscription.follow_run(run.run_id)]
        errors = [event for event in events if event.get("type") == "error"]
        assert errors[0]["error"] == "当前模型调用量大，算力资源紧张，请稍后再试！"
        with chat_run_env() as db:
            assert db.get(ChatMessage, run.message_id).error["error"] == errors[0]["error"]
    finally:
        if not worker.done():
            worker.cancel()
            await _await_worker(worker)


@pytest.mark.asyncio
@pytest.mark.parametrize("first_event", [
    {"type": "ai_message", "delta": "正文"},
    {"type": "thinking", "delta": "思考"},
    {"type": "tool_call_start", "tool_name": "bash", "tool_id": "call-1"},
    {"type": "plan_update", "title": "执行计划", "steps": []},
])
async def test_visible_response_disarms_initial_deadline(chat_run_env, monkeypatch, first_event):
    monkeypatch.setattr(run_constants, "FIRST_RESPONSE_TIMEOUT_SEC", 0.1)
    entered, continued = asyncio.Event(), asyncio.Event()

    async def responding_workflow(**_kwargs):
        yield first_event
        entered.set()
        await asyncio.sleep(0.2)
        continued.set()
        await asyncio.Event().wait()

    run = await _start(responding_workflow, monkeypatch, entered)
    worker = tasks.process_state().active_runs[run.run_id]
    try:
        await asyncio.wait_for(continued.wait(), timeout=1)
        assert control.get_run(run.run_id).status == "running"
    finally:
        await control.cancel_run(run.run_id, user_id="user-1")
        await _await_worker(worker)
    assert control.get_run(run.run_id).status == "cancelled"
