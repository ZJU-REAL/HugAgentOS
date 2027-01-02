"""The step record travels hook → stream → executor → row → replay unchanged."""

from __future__ import annotations

import asyncio
import contextlib

import core.agent.turn.main_turn as runner
import core.runs.events.writer as writer
from core.runs import control
import core.runs.tasks as tasks
import core.chat.worker.reply.inflight_draft as inflight_draft
import pytest
from tests.clock_support import eventually
from core.foundation.db.models import ChatMessage
from core.agent.context.model_steps import assistant_row_replay
from core.chat.compaction.history import normalize_rows
from tests.orchestration.test_model_steps_pipeline import _result, _run, _step
from tests.orchestration.test_model_steps_pipeline import run_env as run_env
from tests.run_support import launch_unsequenced_run


async def _start_run(run_env):
    """Launch the stubbed workflow and give it the assistant row it writes to."""
    run = await launch_unsequenced_run(
        chat_id="chat-1",
        user_id="user-1",
        session_messages=[{"role": "user", "content": "q"}],
        effective_user_message="q",
        raw_user_message="q",
        context={"user_id": "user-1"},
        request_payload={"message": "q"},
        model_name="test-model",
    )
    with run_env() as db:
        db.add(
            ChatMessage(
                message_id=run.message_id,
                chat_id="chat-1",
                role="assistant",
                content="",
            )
        )
        db.commit()
    return run


@pytest.mark.asyncio
async def test_executor_persists_the_step_record_and_history_replays_it(run_env, monkeypatch):
    async def workflow(**_kwargs):
        yield {"type": "thinking", "delta": "先想"}
        yield _step(
            {"type": "thinking", "thinking": "先想"},
            {"type": "tool_call", "id": "call-0", "name": "bash", "input": "{}"},
        )
        yield {
            "type": "tool_call",
            "tool_name": "bash",
            "tool_id": "call-0",
            "tool_args": {"command": "ls"},
        }
        yield {"type": "tool_result", "tool_id": "call-0", "content": "ok"}
        yield _result("call-0")
        yield {"type": "ai_message", "delta": "答案"}
        yield _step({"type": "thinking", "thinking": "再想"}, {"type": "text", "text": "答案"})
        yield {"type": "meta"}

    run = await _run(workflow, monkeypatch)

    with run_env() as db:
        stored = db.get(ChatMessage, run.message_id)
        rows = normalize_rows([db.get(ChatMessage, run.message_id)])
    assert [s["kind"] for s in stored.model_steps] == [
        "assistant",
        "tool_result",
        "assistant",
    ]
    assert stored.content == "答案" and stored.thinking == [{"content": "先想"}]
    assert [r["role"] for r in rows] == ["assistant", "tool", "assistant"]
    assert rows[0]["content"][0]["thinking"] == "先想"
    assert rows[1]["content"][0]["id"] == "call-0"
    assert rows[2]["content"] == [
        {
            "type": "thinking",
            "thinking": "再想",
            "provider": "p",
            "model": "m",
            "protocol": "openai_chat",
        },
        {"type": "text", "text": "答案"},
    ]


@pytest.mark.asyncio
async def test_cancelling_mid_tool_closes_the_dangling_call_in_the_record(run_env, monkeypatch):
    streamed = asyncio.Event()

    async def workflow(**_kwargs):
        yield _step(
            {"type": "thinking", "thinking": "想"},
            {"type": "tool_call", "id": "call-1", "name": "bash", "input": "{}"},
        )
        yield {
            "type": "tool_call",
            "tool_name": "bash",
            "tool_id": "call-1",
            "tool_args": {"command": "sleep 100"},
        }
        streamed.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(runner, "astream_chat_workflow", workflow)
    run = await launch_unsequenced_run(
        chat_id="chat-1",
        user_id="user-1",
        session_messages=[{"role": "user", "content": "hello"}],
        effective_user_message="hello",
        raw_user_message="hello",
        context={"user_id": "user-1"},
        request_payload={"message": "hello"},
        model_name="test-model",
    )
    await asyncio.wait_for(streamed.wait(), timeout=2)
    worker = tasks.process_state().active_runs.get(run.run_id)
    assert await control.cancel_run(run.run_id, user_id="user-1")
    with contextlib.suppress(asyncio.CancelledError, asyncio.TimeoutError):
        await asyncio.wait_for(worker, timeout=3)

    with run_env() as db:
        stored = db.get(ChatMessage, run.message_id)
        rows = normalize_rows([stored])
    assert [s["kind"] for s in stored.model_steps] == ["assistant", "tool_result"]
    assert stored.model_steps[1]["blocks"][0]["state"] == "interrupted"
    assert [r["role"] for r in rows] == ["assistant", "tool", "assistant"]
    assert rows[1]["content"][0]["id"] == "call-1"
    assert rows[-1]["content"] == [{"type": "text", "text": "[本轮回答被用户中断]"}]


@pytest.mark.asyncio
@pytest.mark.parametrize("combined", [True, False])
@pytest.mark.parametrize("fail_once", [True, False])
async def test_tool_success_checkpoint_contains_canonical_result(
    run_env, monkeypatch, combined, fail_once
):
    original_emit = writer.xadd_event
    published_results = []

    async def emit(run_id, offset, event):
        if combined and event.get("type") == "tool_result":
            with run_env() as db:
                stored = db.get(ChatMessage, run.message_id)
                assert stored.model_steps[-1]["kind"] == "tool_result"
                assert stored.model_steps[-1]["blocks"][0]["output"] == "ACTUAL_SUCCESS"
            assert "model_step" not in event
            published_results.append(event)
        await original_emit(run_id, offset, event)

    monkeypatch.setattr(writer, 'xadd_event', emit)
    original_write = inflight_draft.write_row
    failed = []

    def refresh(run_id, owner, write):
        if (
            fail_once
            and not failed
            and any(step["kind"] == "tool_result" for step in write.model_steps or [])
        ):
            failed.append(True)
            raise RuntimeError("injected checkpoint failure")
        return original_write(run_id, owner, write)

    monkeypatch.setattr(inflight_draft, "write_row", refresh)
    reached = asyncio.Event()
    release = asyncio.Event()
    start = asyncio.Event()

    async def workflow(**kwargs):
        await start.wait()
        yield _step(
            {"type": "thinking", "thinking": "A"},
            {"type": "tool_call", "id": "c1", "name": "bash", "input": "{}"},
        )
        yield {
            "type": "tool_call",
            "tool_name": "bash",
            "tool_id": "c1",
            "tool_args": {},
        }
        result = {"type": "tool_result", "tool_id": "c1", "result": "ACTUAL_SUCCESS"}
        if combined:
            result["model_step"] = _result("c1", "ACTUAL_SUCCESS")["step"]
        yield result
        if not combined:
            yield _result("c1", "ACTUAL_SUCCESS")

        reached.set()
        await release.wait()
        yield {"type": "meta"}

    monkeypatch.setattr(runner, "astream_chat_workflow", workflow)
    run = await _start_run(run_env)
    start.set()
    try:
        await asyncio.wait_for(reached.wait(), 5)

        def persisted_steps():
            with run_env() as db:
                steps = db.get(ChatMessage, run.message_id).model_steps or []
                return [s["kind"] for s in steps] == ["assistant", "tool_result"]

        await eventually(persisted_steps)
        with run_env() as db:
            row = db.get(ChatMessage, run.message_id)

            replay = assistant_row_replay(
                content=row.content,
                model_steps=row.model_steps,
            )

            assert [s["kind"] for s in row.model_steps] == ["assistant", "tool_result"]
            assert replay[-1]["content"][0]["output"] == "ACTUAL_SUCCESS"
            if combined:
                assert published_results
    finally:
        release.set()
        task = tasks.process_state().active_runs.get(run.run_id)
        if task is not None:
            await asyncio.wait_for(task, 10)
