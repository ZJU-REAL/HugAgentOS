"""Behavioral regression coverage."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import core.agent_runtime.runner as runner
import core.chat.runtime.recovery as recovery
import core.chat.runtime.worker as worker
import core.runs.events.store as store
import core.runs.events.writer as writer
import core.runs.runtime as runtime
import pytest
from core.chat.projection.codec import chat_projection_codec
from core.chat.steer_queue import SteerQueue
from core.db.models import ChatMessage, ChatRun, ChatRunOperation, ChatSteerQueueItem
from core.ontology import runtime_policy
from core.runs import constants as run_constants
from core.runs.journal import RunJournal
from tests.orchestration.conftest import (
    accept_chat_run,
    async_noop,
    expire_run_lease,
    stub_post_run_side_effects,
)
from tests.orchestration.recovery_test_support import recovery_env


def _worker_args(context: dict | None = None) -> dict:
    return {
        "session_messages": [{"role": "user", "content": "hello"}],
        "effective_user_message": "hello",
        "raw_user_message": "hello",
        "context": {"user_id": "user-1"} if context is None else context,
        "model_name": "test-model",
    }


def _capture_registrations(monkeypatch) -> list[tuple[str, str]]:
    registered: list[tuple[str, str]] = []

    def register(run_id, coro, *, name):
        registered.append((run_id, name))
        coro.close()

    monkeypatch.setattr(runtime, "register_run_task", register)
    return registered


@pytest.mark.asyncio
async def test_automation_prompt_injects_durable_binding_and_recovery_surface(recovery_env, monkeypatch):
    sessions = recovery_env
    from core.db import engine as db_engine
    from core.models import selection as user_model_selection
    from features.automation.capabilities import TaskCapabilities
    from features.automation.service import AutomationService
    from orchestration.automations.automation_conversation import execute_prompt

    monkeypatch.setattr(db_engine, "SessionLocal", sessions)
    monkeypatch.setattr(user_model_selection, "resolve_effective_chat_model_name", lambda: "test-model")
    monkeypatch.setattr(runtime_policy, "build_user_ontology_runtime", lambda **_kwargs: (False, {}))
    captured = {}

    async def bound_workflow(*, context, **_kwargs):
        captured.update(context)
        yield {"type": "content", "delta": "automation result"}
        yield {"type": "meta", "usage": {"total_tokens": 2}}

    monkeypatch.setattr(runner, "astream_chat_workflow", bound_workflow)
    stream = store.LocalRunEventStream(chat_projection_codec())
    monkeypatch.setattr(store, "get_run_event_stream", lambda: stream)

    with sessions() as db:
        task = AutomationService(db).create_task(
            user_id="user-1", task_type="prompt", prompt="collect evidence", cron_expression="0 18 * * *"
        )
        task_id = task.task_id

    chat_id, text, _usage = await execute_prompt(
        user_id="user-1", task_name="nightly", prompt="collect evidence", task_id=task_id,
        capabilities=TaskCapabilities(mcp_ids=["web-search"], skill_ids=["research"]),
    )

    assert text == "automation result"
    assert captured["run_id"] and captured["journal_owner"] and captured["automation_run"] is True
    with sessions() as db:
        row = db.get(ChatRun, captured["run_id"])
        assert (row.chat_id, row.status) == (chat_id, "completed")
        context = row.recovery_snapshot["worker_args"]["context"]
        assert context["automation_run"] is True
        assert context["enabled_mcps"] == ["web-search"]
        assert context["enabled_skills"] == ["research"]


@pytest.mark.asyncio
async def test_startup_recovery_re_registers_accepted_chat_without_failing_it(recovery_env, monkeypatch):
    sessions = recovery_env
    row = accept_chat_run(
        sessions, "run-accepted", request_payload={"kind": "chat", "message": "hello"}, worker_args=_worker_args()
    )
    registered = _capture_registrations(monkeypatch)

    assert await recovery.recover_orphan_runs() == 1
    assert registered == [(row.run_id, f"chat_run_recovery:{row.run_id}")]
    with sessions() as db:
        recovered = db.get(ChatRun, row.run_id)
        assert (recovered.status, recovered.error_message) == ("pending", None)


@pytest.mark.asyncio
async def test_startup_recovery_commits_saved_model_output_without_second_model_call(recovery_env, monkeypatch):
    sessions = recovery_env
    journal = RunJournal(sessions)
    row = accept_chat_run(sessions, "run-model-done", request_payload={"kind": "chat", "message": "hello"})
    assert journal.claim(row.run_id, owner="dead-worker", lease_seconds=60)
    journal.save_snapshot(
        row.run_id, owner="dead-worker", phase="model_completed", safety="replayable",
        snapshot={
            "assistant_content": "durable answer",
            "message_id": row.message_id,
            "model_name": "test-model",
            "tool_calls": [{"id": "read-1", "name": "read", "output": "ok"}],
            "usage": {"input_tokens": 3, "output_tokens": 2},
            "extra_data": {"route": "main", "message_id": row.message_id},
        },
    )
    expire_run_lease(sessions, row.run_id)
    registered = _capture_registrations(monkeypatch)

    assert await recovery.recover_orphan_runs() == 1
    assert registered == []
    with sessions() as db:
        recovered = db.get(ChatRun, row.run_id)
        message = db.get(ChatMessage, row.message_id)
        assert (recovered.status, recovered.run_phase) == ("completed", "completed")
        assert message.content == "durable answer"
        assert message.usage == {"input_tokens": 3, "output_tokens": 2}


@pytest.mark.asyncio
async def test_model_snapshot_recovery_also_commits_queued_handoff(recovery_env, monkeypatch):
    sessions = recovery_env
    journal = RunJournal(sessions)
    row = accept_chat_run(
        sessions, "run-model-handoff", request_payload={"kind": "chat", "message": "hello"},
        worker_args=_worker_args({"chat_id": "chat-1", "user_id": "user-1"}),
    )
    assert journal.claim(row.run_id, owner="dead-worker", lease_seconds=60)
    queued = SteerQueue(sessions).accept(
        target_run_id=row.run_id, chat_id="chat-1", user_id="user-1",
        steer_id="follow-after-recovery", message="恢复后继续执行", delivery_mode="follow_up", replace_latest=False,
    )
    journal.save_snapshot(
        row.run_id, owner="dead-worker", phase="model_completed", safety="replayable",
        snapshot={
            "assistant_content": "durable answer", "message_id": row.message_id,
            "model_name": "test-model", "usage": {}, "context": {"chat_id": "chat-1", "user_id": "user-1"},
        },
    )
    expire_run_lease(sessions, row.run_id)

    registered = _capture_registrations(monkeypatch)
    projected_events = []

    async def capture_event(_run_id, _offset, event):
        projected_events.append(event)

    monkeypatch.setattr(writer, "xadd_event", capture_event)
    monkeypatch.setattr(writer, "expire_stream", async_noop)
    stub_post_run_side_effects(monkeypatch)

    assert await recovery.recover_orphan_runs() == 1
    assert len(registered) == 1
    assert registered[0][1].startswith("chat_run_handoff_recovery:")
    next_run_id = registered[0][0]
    assert [event["type"] for event in projected_events] == ["queued_run_started", run_constants.TERMINAL_TYPE]
    assert (projected_events[0]["run_id"], projected_events[0]["message"]) == (next_run_id, "恢复后继续执行")
    with sessions() as db:
        assert db.get(ChatRun, row.run_id).status == "completed"
        assert db.get(ChatRun, next_run_id).status == "pending"
        applied = db.get(ChatSteerQueueItem, queued.queue_id)
        assert (applied.status, applied.applied_run_id) == ("applied", next_run_id)
        queued_message = (
            db.query(ChatMessage)
            .filter(ChatMessage.extra_data["steer_queue_id"].as_string() == queued.queue_id)
            .one()
        )
        assert queued_message.content == "恢复后继续执行"


@pytest.mark.asyncio
async def test_unknown_tool_result_pauses_and_emits_compatible_terminal_projection(recovery_env, monkeypatch):
    sessions = recovery_env
    journal = RunJournal(sessions)
    row = accept_chat_run(sessions, "run-unknown-tool")
    assert journal.claim(row.run_id, owner="dead-worker", lease_seconds=60)
    journal.append_operation(
        row.run_id, owner="dead-worker", operation_type="tool_result_observed",
        phase="tool_result_unknown", safety="unknown_side_effect",
    )
    expire_run_lease(sessions, row.run_id)
    projected = []

    async def terminal(run_id, *, chat_id, error_text, cancelled=False):
        projected.append((run_id, chat_id, error_text, cancelled))

    monkeypatch.setattr(writer, "_write_terminal_to_stream", terminal)

    assert await recovery.recover_orphan_runs() == 1
    with sessions() as db:
        recovered = db.get(ChatRun, row.run_id)
        assert recovered.status == "needs_attention"
        assert recovered.failure_reason == "unknown tool result requires recovery decision"
    assert projected == [(row.run_id, "chat-1", "任务在工具结果不确定的安全边界暂停，等待恢复决策", False)]


@pytest.mark.asyncio
async def test_real_worker_journals_model_and_message_safe_points(recovery_env, monkeypatch):
    sessions = recovery_env
    row = accept_chat_run(
        sessions, "run-worker", request_payload={"kind": "chat", "message": "hello"}, worker_args=_worker_args()
    )
    emitted = []

    async def workflow(**_kwargs):
        yield {"type": "model_dispatch"}
        yield {"type": "content", "delta": "durable "}
        yield {"type": "content", "delta": "answer"}
        yield {"type": "meta", "route": "main", "is_markdown": False, "usage": {"input_tokens": 4, "output_tokens": 2}}

    async def emit(_run_id, offset, event):
        emitted.append((offset, dict(event)))

    monkeypatch.setattr(runner, "astream_chat_workflow", workflow)
    monkeypatch.setattr(writer, "xadd_event", emit)
    monkeypatch.setattr(writer, "expire_stream", async_noop)
    stub_post_run_side_effects(monkeypatch)

    await worker._run_workflow(
        run_id=row.run_id, chat_id=row.chat_id, user_id=row.user_id, message_id=row.message_id,
        session_messages=[{"role": "user", "content": "hello"}],
        effective_user_message="hello", raw_user_message="hello",
        context={"user_id": "user-1"}, model_name="test-model", journal_owner="worker:test",
    )

    with sessions() as db:
        completed = db.get(ChatRun, row.run_id)
        message = db.get(ChatMessage, row.message_id)
        operations = (
            db.query(ChatRunOperation)
            .filter(ChatRunOperation.run_id == row.run_id)
            .order_by(ChatRunOperation.operation_seq)
            .all()
        )
        assert (completed.status, completed.run_phase, completed.lease_owner) == ("completed", "completed", None)
        assert message.content == "durable answer"
        assert [item.operation_type for item in operations] == [
            "worker_started", "model_dispatch", "snapshot_saved", "message_committed", "run_completed",
        ]
        assert [item.operation_seq for item in operations] == [1, 2, 3, 4, 5]
    assert emitted[-1][1]["type"] == run_constants.TERMINAL_TYPE


@pytest.mark.asyncio
async def test_recovered_model_steps_are_stored_canonical(recovery_env, monkeypatch):
    """A snapshot saved before every writer canonicalized (a result recorded after
    the next model step) is stored in the canonical shape when recovery commits it."""
    from core.llm.runtime.model_steps import canonical_steps, stored_record

    def assistant(*blocks):
        return {"schema": "harness.steps.v1", "kind": "assistant", "provider": "p",
                "model": "m", "protocol": "openai_chat", "blocks": list(blocks)}

    late = [
        assistant({"type": "tool_call", "id": "plan", "name": "update_plan", "input": "{}"}),
        assistant({"type": "text", "text": "answer"}),
        {"schema": "harness.steps.v1", "kind": "tool_result", "blocks": [
            {"type": "tool_result", "id": "plan", "name": "update_plan", "output": "ok", "state": "success"}]},
    ]
    assert stored_record(late) != late
    sessions = recovery_env
    journal = RunJournal(sessions)
    row = journal.accept(
        run_id="run-steps-done",
        message_id="msg-steps-done",
        chat_id="chat-1",
        user_id="user-1",
        request_payload={"kind": "chat", "message": "hello"},
        recovery_snapshot={"kind": "chat", "worker_args": {}},
    )
    assert journal.claim(row.run_id, owner="dead-worker", lease_seconds=60)
    journal.save_snapshot(
        row.run_id,
        owner="dead-worker",
        phase="model_completed",
        safety="replayable",
        snapshot={
            "assistant_content": "answer",
            "message_id": row.message_id,
            "model_steps": late,
            "extra_data": {"route": "main", "message_id": row.message_id},
        },
    )
    with sessions() as db:
        db.query(ChatRun).filter(ChatRun.run_id == row.run_id).update(
            {"lease_expires_at": datetime.now(timezone.utc) - timedelta(seconds=1)}
        )
        db.commit()
    monkeypatch.setattr(runtime, 'register_run_task', lambda *args, **kwargs: None)

    assert await recovery.recover_orphan_runs() == 1
    with sessions() as db:
        stored = db.get(ChatMessage, row.message_id).model_steps
    assert stored == canonical_steps(late) == stored_record(stored)
