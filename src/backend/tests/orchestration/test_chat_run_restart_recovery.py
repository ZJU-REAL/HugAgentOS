"""Behavioral regression coverage."""

from __future__ import annotations

import core.agent.turn.main_turn as runner
import core.chat.worker.lifecycle as worker
import core.chat.worker.recovery.orphan_runs as recovery
import core.runs.events.writer as writer
import core.runs.tasks as tasks
import pytest
from core.chat.steering.queue import SteerQueue
from core.chat.worker.turn_state import TurnInput, TurnTarget
from core.foundation.db.models import ChatMessage, ChatRun, ChatRunOperation, ChatSteerQueueItem
from core.runs import constants as run_constants
from core.runs.journal.run_journal import RunJournal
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

    monkeypatch.setattr(tasks, "register_run_task", register)
    return registered


@pytest.mark.asyncio
async def test_startup_recovery_re_registers_accepted_chat_without_failing_it(
    recovery_env, monkeypatch
):
    sessions = recovery_env
    row = accept_chat_run(
        sessions,
        "run-accepted",
        request_payload={"kind": "chat", "message": "hello"},
        worker_args=_worker_args(),
    )
    registered = _capture_registrations(monkeypatch)

    assert await recovery.recover_orphan_runs() == 1
    assert registered == [(row.run_id, f"chat_run_recovery:{row.run_id}")]
    with sessions() as db:
        recovered = db.get(ChatRun, row.run_id)
        assert (recovered.status, recovered.error_message) == ("pending", None)


@pytest.mark.asyncio
async def test_startup_recovery_commits_saved_model_output_without_second_model_call(
    recovery_env, monkeypatch
):
    sessions = recovery_env
    journal = RunJournal(sessions)
    row = accept_chat_run(
        sessions, "run-model-done", request_payload={"kind": "chat", "message": "hello"}
    )
    assert journal.claim(row.run_id, owner="dead-worker", lease_seconds=60)
    journal.save_snapshot(
        row.run_id,
        owner="dead-worker",
        phase="model_completed",
        safety="replayable",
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
        sessions,
        "run-model-handoff",
        request_payload={"kind": "chat", "message": "hello"},
        worker_args=_worker_args({"chat_id": "chat-1", "user_id": "user-1"}),
    )
    assert journal.claim(row.run_id, owner="dead-worker", lease_seconds=60)
    queued = SteerQueue(sessions).accept(
        target_run_id=row.run_id,
        chat_id="chat-1",
        user_id="user-1",
        steer_id="follow-after-recovery",
        message="恢复后继续执行",
        delivery_mode="follow_up",
        replace_latest=False,
    )
    journal.save_snapshot(
        row.run_id,
        owner="dead-worker",
        phase="model_completed",
        safety="replayable",
        snapshot={
            "assistant_content": "durable answer",
            "message_id": row.message_id,
            "model_name": "test-model",
            "usage": {},
            "context": {"chat_id": "chat-1", "user_id": "user-1"},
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
    assert [event["type"] for event in projected_events] == [
        "queued_run_started",
        run_constants.TERMINAL_TYPE,
    ]
    assert (projected_events[0]["run_id"], projected_events[0]["message"]) == (
        next_run_id,
        "恢复后继续执行",
    )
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
async def test_unknown_tool_result_pauses_and_emits_compatible_terminal_projection(
    recovery_env, monkeypatch
):
    sessions = recovery_env
    journal = RunJournal(sessions)
    row = accept_chat_run(sessions, "run-unknown-tool")
    assert journal.claim(row.run_id, owner="dead-worker", lease_seconds=60)
    journal.append_operation(
        row.run_id,
        owner="dead-worker",
        operation_type="tool_result_observed",
        phase="tool_result_unknown",
        safety="unknown_side_effect",
    )
    expire_run_lease(sessions, row.run_id)
    projected = []

    async def terminal(run_id, *, chat_id, error_text, cancelled=False):
        projected.append((run_id, chat_id, error_text, cancelled))

    monkeypatch.setattr(writer, "write_terminal_to_stream", terminal)

    assert await recovery.recover_orphan_runs() == 1
    with sessions() as db:
        recovered = db.get(ChatRun, row.run_id)
        assert recovered.status == "needs_attention"
        assert recovered.failure_reason == "unknown tool result requires recovery decision"
    assert projected == [
        (row.run_id, "chat-1", "任务在工具结果不确定的安全边界暂停，等待恢复决策", False)
    ]


@pytest.mark.asyncio
async def test_real_worker_journals_model_and_message_safe_points(recovery_env, monkeypatch):
    sessions = recovery_env
    row = accept_chat_run(
        sessions,
        "run-worker",
        request_payload={"kind": "chat", "message": "hello"},
        worker_args=_worker_args(),
    )
    emitted = []

    async def workflow(**_kwargs):
        yield {"type": "model_dispatch"}
        yield {"type": "content", "delta": "durable "}
        yield {"type": "content", "delta": "answer"}
        yield {
            "type": "meta",
            "route": "main",
            "is_markdown": False,
            "usage": {"input_tokens": 4, "output_tokens": 2},
        }

    async def emit(_run_id, offset, event):
        emitted.append((offset, dict(event)))

    monkeypatch.setattr(runner, "astream_chat_workflow", workflow)
    monkeypatch.setattr(writer, "xadd_event", emit)
    monkeypatch.setattr(writer, "expire_stream", async_noop)
    stub_post_run_side_effects(monkeypatch)

    await worker._run_turn(
        TurnTarget(
            run_id=row.run_id, chat_id=row.chat_id, user_id=row.user_id, message_id=row.message_id
        ),
        TurnInput(
            session_messages=[{"role": "user", "content": "hello"}],
            effective_user_message="hello",
            raw_user_message="hello",
            context={"user_id": "user-1"},
            model_name="test-model",
        ),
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
        assert (completed.status, completed.run_phase, completed.lease_owner) == (
            "completed",
            "completed",
            None,
        )
        assert message.content == "durable answer"
        assert [item.operation_type for item in operations] == [
            "worker_started",
            "model_dispatch",
            "snapshot_saved",
            "message_committed",
            "run_completed",
        ]
        assert [item.operation_seq for item in operations] == [1, 2, 3, 4, 5]
    assert emitted[-1][1]["type"] == run_constants.TERMINAL_TYPE
