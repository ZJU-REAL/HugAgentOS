"""Cross-module fault injections for the integrated durable Harness."""

from __future__ import annotations

import core.chat.runtime.handoff as runtime_handoff
import core.runs.events.store as run_event_stream
import fakeredis.aioredis
import pytest
from core.chat.sequencer import ChatBusyError, ChatSequencer
from core.chat.service import ChatService
from core.chat.steer_queue import SteerQueue
from core.db.models import ChatMessage, ChatRun, ChatSession, ChatSteerQueueItem
from core.runs.journal import RunJournal, RunLeaseLost
from tests.db_support import file_engine, session_factory
from tests.orchestration.conftest import expire_run_lease


@pytest.fixture()
def harness_sessions(tmp_path):
    engine = file_engine(tmp_path / "harness-fault-matrix.sqlite")
    sessions = session_factory(engine)
    with sessions() as db:
        db.add(ChatSession(chat_id="chat-1", user_id="user-1", title="fault matrix"))
        db.commit()
    yield sessions
    engine.dispose()


def _accept_main(sessions, user_content: str):
    with sessions() as db:
        return ChatSequencer(db).accept_main_run(
            chat_id="chat-1", user_id="user-1", user_content=user_content, request_payload={"kind": "chat"}
        )


def _accept_steer(sessions, run_id: str, steer_id: str, message: str, **extra):
    return SteerQueue(sessions).accept(
        target_run_id=run_id, chat_id="chat-1", user_id="user-1",
        steer_id=steer_id, message=message, replace_latest=False, **extra,
    )


def _commit_handoff(db, run_id: str) -> dict:
    handoff = runtime_handoff._commit_queued_handoff_in_session(
        db, source_run_id=run_id, chat_id="chat-1", user_id="user-1",
        context={"chat_id": "chat-1", "user_id": "user-1"}, model_name="test-model",
    )
    assert handoff is not None
    return handoff


def test_terminal_commit_atomically_transfers_writer_and_sequence(harness_sessions):
    sessions = harness_sessions
    accepted = _accept_main(sessions, "first turn")
    journal = RunJournal(sessions)
    owner = "fault-matrix-owner"
    assert journal.claim(accepted.run.run_id, owner=owner, lease_seconds=90)
    queued = _accept_steer(sessions, accepted.run.run_id, "follow-after-complete", "queued follow-up", delivery_mode="follow_up")
    prepared: dict = {}

    def commit_output_and_handoff(db) -> None:
        ChatService(db).upsert_message(
            chat_id="chat-1", role="assistant", content="first answer",
            message_id=accepted.run.message_id, chat_seq=accepted.run.assistant_chat_seq, extra_data={}, commit=False,
        )
        prepared.update(_commit_handoff(db, accepted.run.run_id))

    assert journal.complete(accepted.run.run_id, owner=owner, status="completed", commit_effect=commit_output_and_handoff)

    with sessions() as db:
        source = db.get(ChatRun, accepted.run.run_id)
        successor = db.get(ChatRun, prepared["run_id"])
        queue_row = db.get(ChatSteerQueueItem, queued.queue_id)
        messages = db.query(ChatMessage).filter(ChatMessage.chat_id == "chat-1").order_by(ChatMessage.chat_seq).all()
        assert (source.status, source.writer_slot) == ("completed", None)
        assert (successor.status, successor.writer_slot, successor.assistant_chat_seq) == ("pending", "main", 4)
        assert (queue_row.status, queue_row.applied_run_id) == ("applied", successor.run_id)
        assert [(row.chat_seq, row.role, row.content) for row in messages] == [
            (1, "user", "first turn"), (2, "assistant", "first answer"), (3, "user", "queued follow-up"), (4, "assistant", ""),
        ]
        with pytest.raises(ChatBusyError):
            ChatSequencer(db).accept_main_run(
                chat_id="chat-1", user_id="user-1", user_content="must remain fenced", request_payload={"kind": "chat"}
            )


def test_terminal_commit_hands_late_steer_to_successor_run(harness_sessions, monkeypatch):
    from core.chat import steer as chat_steer_service

    sessions = harness_sessions
    accepted = _accept_main(sessions, "first turn")
    journal = RunJournal(sessions)
    owner = "late-steer-finisher"
    assert journal.claim(accepted.run.run_id, owner=owner, lease_seconds=90)
    queued = _accept_steer(sessions, accepted.run.run_id, "late-steer", "answer this instead", delivery_mode="steer")
    prepared: dict = {}

    assert journal.complete(
        accepted.run.run_id, owner=owner, status="completed",
        commit_effect=lambda db: prepared.update(_commit_handoff(db, accepted.run.run_id)),
    )

    with sessions() as db:
        source = db.get(ChatRun, accepted.run.run_id)
        successor = db.get(ChatRun, prepared["run_id"])
        queue_row = db.get(ChatSteerQueueItem, queued.queue_id)
        assert (source.status, source.writer_slot) == ("completed", None)
        assert (successor.status, successor.writer_slot) == ("pending", "main")
        assert (queue_row.status, queue_row.applied_run_id) == ("applied", successor.run_id)
        assert successor.recovery_snapshot["worker_args"]["raw_user_message"] == queued.message

    monkeypatch.setattr(chat_steer_service, "SessionLocal", sessions)
    payload = chat_steer_service.list_run_steers(accepted.run.run_id)[0]
    assert payload["applied_run_message_id"] == successor.message_id
    assert payload["applied_user_message_id"] == prepared["user_message_id"]
    assert payload["applied_run_status"] == "pending"


@pytest.mark.asyncio
async def test_redis_projection_loss_keeps_db_recovery_and_fences_old_owner(harness_sessions):
    sessions = harness_sessions
    accepted = _accept_main(sessions, "perform a tool effect")
    with sessions() as db:
        row = db.get(ChatRun, accepted.run.run_id)
        row.recovery_snapshot = {
            "kind": "chat",
            "worker_args": {
                "session_messages": [],
                "effective_user_message": "perform a tool effect",
                "raw_user_message": "perform a tool effect",
                "context": {},
            },
        }
        row.snapshot_version = 1
        row.run_phase = "accepted"
        db.commit()

    queued = _accept_steer(sessions, accepted.run.run_id, "db-survives-redis", "durable instruction")
    journal = RunJournal(sessions)
    owner = "crashed-owner"
    assert journal.claim(accepted.run.run_id, owner=owner, lease_seconds=90)
    journal.append_operation(
        accepted.run.run_id, owner=owner, operation_type="tool_result_unknown",
        phase="tool_result_unknown", safety="unknown_side_effect", payload={"effect_id": "effect-1"},
    )

    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    stream_key = run_event_stream.redis_stream_key(accepted.run.run_id)
    await redis.xadd(stream_key, {"data": '{"type":"partial"}'})
    await redis.flushall()
    assert await redis.exists(stream_key) == 0

    expire_run_lease(sessions, accepted.run.run_id)
    assert [(item.run_id, item.action) for item in journal.recover()] == [(accepted.run.run_id, "needs_attention")]

    with sessions() as db:
        recovered = db.get(ChatRun, accepted.run.run_id)
        durable_queue = db.get(ChatSteerQueueItem, queued.queue_id)
        assert (recovered.status, recovered.writer_slot) == ("needs_attention", None)
        assert (durable_queue.status, durable_queue.message) == ("accepted", "durable instruction")

    with pytest.raises(RunLeaseLost):
        journal.append_operation(
            accepted.run.run_id, owner=owner, operation_type="late_write",
            phase="message_committed", safety="side_effect_committed",
        )
