"""The plan bar and canonical tool results survive the workflow and persistence."""

from __future__ import annotations

import json
from types import SimpleNamespace

import core.agent_runtime.runner as runner
import core.chat.plan_progress as plan_progress
import core.runs.events.writer as writer
import core.chat.runtime.inflight_draft as inflight_draft
import pytest
from agentscope.message import Msg, ToolResultBlock
from core.db.models import ChatMessage
from core.chat.compaction.history import normalize_rows
from tests.orchestration.conftest import patch_streaming_workflow
from tests.orchestration.test_model_steps_pipeline import _fake, _run, _step, _stream_events
from tests.orchestration.test_model_steps_pipeline import run_env as run_env


@pytest.mark.asyncio
@pytest.mark.parametrize("persist_result", [True, False])
async def test_plan_bar_and_canonical_results_survive_workflow_and_persistence(
    run_env, monkeypatch, persist_result
):
    async def stream(_self, _messages, _context):
        plan = {
            "title": "Plan",
            "steps": [{"title": "Read", "status": "in_progress"}],
        }
        result = ToolResultBlock(
            type="tool_result",
            id="plan-1",
            name="update_plan",
            output="Plan updated: 1 in progress",
            state="success",
        )
        state = SimpleNamespace(
            pending_mcp_progress=[],
            user_id="",
            chat_id="",
            run_id="",
            # What DurableToolDispatch records: the tool's result metadata,
            # which carries update_plan's resolved checklist.
            tool_effect_links={"plan-1": {"plan": plan}},
            apply_request_context=lambda ctx, text: None,
            context=[Msg(name="assistant", role="assistant", content=[result])],
            pending_model_steps=[
                _step(
                    {
                        "type": "tool_call",
                        "id": "plan-1",
                        "name": "update_plan",
                        "input": "{}",
                    }
                )["step"]
            ],
        )
        events = [
            _fake("ModelCallEndEvent", input_tokens=1, output_tokens=1),
            _fake(
                "ToolCallStartEvent",
                tool_call_id="plan-1",
                tool_call_name="update_plan",
            ),
            _fake("ToolCallDeltaEvent", tool_call_id="plan-1", delta=json.dumps(plan)),
            _fake("ToolCallEndEvent", tool_call_id="plan-1"),
            _fake(
                "ToolResultEndEvent",
                tool_call_id="plan-1",
                tool_call_name="update_plan",
                state="success",
            ),
        ]
        for item in await _stream_events(events, state):
            yield item

    patch_streaming_workflow(
        monkeypatch, stream_fn=stream, patch_db_session=False, patch_prepare_main=True
    )
    if not persist_result:
        original_write = inflight_draft.write_row

        def fail_result(run_id, owner, write):
            if any(s["kind"] == "tool_result" for s in write.model_steps or []):
                raise RuntimeError("injected result persistence failure")
            return original_write(run_id, owner, write)

        monkeypatch.setattr(inflight_draft, "write_row", fail_result)
    saved_plans = []
    monkeypatch.setattr(
        plan_progress, 'save_plan_progress', lambda chat, plan: saved_plans.append(plan)
    )
    published = []
    original_emit = writer.xadd_event

    async def emit(run_id, offset, event):
        published.append(event)
        await original_emit(run_id, offset, event)

    monkeypatch.setattr(writer, 'xadd_event', emit)
    run = await _run(runner.astream_chat_workflow, monkeypatch)
    if not persist_result:
        assert not saved_plans
        assert not any(event["type"] == "plan_update" for event in published)
        assert any(event["type"] == "error" for event in published)
        return
    with run_env() as db:
        row = db.get(ChatMessage, run.message_id)
        replay = normalize_rows([row])
        assert [step["kind"] for step in row.model_steps] == [
            "assistant",
            "tool_result",
        ]
        assert row.model_steps[1]["blocks"][0]["output"] == "Plan updated: 1 in progress"
    assert [row["role"] for row in replay] == ["assistant", "tool"]
    assert saved_plans and saved_plans[0]["title"] == "Plan"
    assert any(event["type"] == "plan_update" for event in published)
    assert not any(
        event["type"] in ("tool_call", "tool_result") and event.get("tool_name") == "update_plan"
        for event in published
    )
