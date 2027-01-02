"""Hand a finished turn's chat to the instruction that waited for it, as the next run."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Dict, Optional

import core.chat.messages.inflight as inflight
import core.foundation.db.engine as engine
import core.foundation.db.models as models
import core.runs.events.writer as writer
import core.runs.journal.run_journal as run_journal
import core.runs.ownership as ownership
from core.chat.compaction.service import load_history
from core.chat.service import ChatService
from core.chat.steering.queue import SteerQueue
from core.chat.worker.turn_state import TurnInput, TurnTarget
from core.foundation.db.models import ChatRun, ChatSteerQueueItem
from core.foundation.db.models.chat import reserve_chat_sequences
from core.foundation.db.threads import run_db
from core.foundation.infra.logging import get_logger
from core.foundation.infra.time import utc_now
from core.runs import control
from core.runs.journal.snapshot_json import json_safe
from core.runs.journal.types import NewRun

logger = get_logger(__name__)


@dataclass(frozen=True)
class QueuedSuccessor:
    """The run a finished turn handed the chat to, committed together with that turn."""

    target: TurnTarget
    turn_input: TurnInput
    user_message_id: str
    queue_id: str
    steer_id: str
    steer_seq: int
    delivery_mode: str


def _successor_message_id(queue_id: str, role: str) -> str:
    """The same queued item handed over again after a crash writes the same rows."""
    return f"msg_{uuid.uuid5(uuid.NAMESPACE_URL, f'{queue_id}:{role}').hex[:16]}"


def _successor_context(
    context: Dict[str, Any], target: TurnTarget, handoff: ChatSteerQueueItem, root_run_id: str
) -> Dict[str, Any]:
    carried = json_safe(dict(context or {}))
    carried.pop("journal_owner", None)
    return {
        **carried,
        "run_id": target.run_id,
        "message_id": target.message_id,
        "chat_id": target.chat_id,
        "user_id": target.user_id,
        "handoff_queue_id": handoff.queue_id,
        "handoff_delivery_mode": handoff.delivery_mode,
        "handoff_root_run_id": root_run_id,
    }


def commit_queued_handoff_in_session(
    db,
    *,
    source_run_id: str,
    chat_id: str,
    user_id: str,
    context: Dict[str, Any],
    model_name: Optional[str],
) -> Optional[QueuedSuccessor]:
    """Atomically consume one terminal queued item and stage its ChatRun.

    This includes a steer accepted after the source run crossed its final safe
    model/tool boundary. Such an instruction can no longer enter the source
    ReAct loop, so completion hands it to a successor instead of stranding it.
    """
    source_run = db.get(models.ChatRun, source_run_id)
    if source_run is None:
        return None
    root_run_id = str(context.get("handoff_root_run_id") or source_run_id)
    handoff = SteerQueue.consume_next_handoff_in_session(
        db,
        source_run_id=source_run_id,
        root_run_id=root_run_id,
        chat_id=chat_id,
        applied_operation_seq=int(source_run.operation_seq or 0) + 1,
    )
    if handoff is None or not handoff.applied_run_id:
        return None
    if context.get("steer_batch_handoff"):
        # A run whose steering takes every waiting steer at one boundary (opt-in, see
        # SteeringHook take_batch): the steers still waiting for the source go to the
        # successor too, so it reads them together, in order, instead of one run each.
        SteerQueue.retarget_waiting(
            db,
            chat_id=chat_id,
            from_runs={source_run_id, root_run_id},
            to_run=handoff.applied_run_id,
        )

    first_seq = reserve_chat_sequences(db, chat_id, count=2, owner_user_id=user_id)
    target = TurnTarget(
        run_id=handoff.applied_run_id,
        chat_id=chat_id,
        user_id=user_id,
        message_id=_successor_message_id(handoff.queue_id, "assistant"),
        assistant_chat_seq=first_seq + 1,
    )
    chat_service = ChatService(db)
    # Read back from the rows of this transaction, the step record included, never
    # rebuilt from text the source run held in memory.
    history = load_history(chat_service, chat_id, repair=False)
    successor = QueuedSuccessor(
        target=target,
        turn_input=TurnInput(
            session_messages=[*history, {"role": "user", "content": handoff.message}],
            effective_user_message=handoff.message,
            raw_user_message=handoff.message,
            context=_successor_context(context, target, handoff, root_run_id),
            model_name=model_name,
        ),
        user_message_id=_successor_message_id(handoff.queue_id, "user"),
        queue_id=handoff.queue_id,
        steer_id=handoff.steer_id,
        steer_seq=handoff.steer_seq,
        delivery_mode=handoff.delivery_mode,
    )
    run_journal.RunJournal.accept_in_session(
        db, _successor_run(source_run, successor, user_chat_seq=first_seq)
    )
    _add_successor_rows(db, chat_service, successor, source_run_id, user_chat_seq=first_seq)
    return successor


def _add_successor_rows(
    db,
    chat_service: ChatService,
    successor: QueuedSuccessor,
    source_run_id: str,
    *,
    user_chat_seq: int,
) -> None:
    """The queued instruction as a user message, and the empty row its answer goes to."""
    target, turn_input = successor.target, successor.turn_input
    chat_service.upsert_message(
        chat_id=target.chat_id,
        role="user",
        content=turn_input.raw_user_message,
        model=turn_input.model_name,
        message_id=successor.user_message_id,
        chat_seq=user_chat_seq,
        extra_data={
            "queued_handoff": True,
            "steer_queue_id": successor.queue_id,
            "steer_id": successor.steer_id,
            "steer_seq": successor.steer_seq,
            "delivery_mode": successor.delivery_mode,
            "source_run_id": source_run_id,
            "run_id": target.run_id,
        },
        commit=False,
    )
    db.add(
        inflight.new_assistant_row(
            message_id=target.message_id,
            chat_id=target.chat_id,
            chat_seq=target.assistant_chat_seq,
            run_id=target.run_id,
            model=turn_input.model_name,
            created_at=utc_now(),
        )
    )
    db.flush()


def _successor_run(
    source_run: ChatRun, successor: QueuedSuccessor, *, user_chat_seq: int
) -> NewRun:
    target = successor.target
    request_payload = {
        **(source_run.request_payload or {}),
        "message": successor.turn_input.raw_user_message,
        "chat_id": target.chat_id,
        "attachments": [],
        "handoff": {
            "queue_id": successor.queue_id,
            "steer_id": successor.steer_id,
            "delivery_mode": successor.delivery_mode,
            "source_run_id": source_run.run_id,
        },
    }
    return NewRun(
        run_id=target.run_id,
        message_id=target.message_id,
        chat_id=target.chat_id,
        user_id=target.user_id,
        request_payload=json_safe(request_payload),
        recovery_snapshot=json_safe(successor.turn_input.recovery_snapshot()),
        user_message_id=successor.user_message_id,
        user_chat_seq=user_chat_seq,
        assistant_chat_seq=target.assistant_chat_seq,
        writer_slot="main",
    )


def queued_run_started_event(source_run_id: str, successor: QueuedSuccessor) -> Dict[str, Any]:
    return {
        "type": "queued_run_started",
        "chat_id": successor.target.chat_id,
        "source_run_id": source_run_id,
        "run_id": successor.target.run_id,
        "message_id": successor.target.message_id,
        "user_message_id": successor.user_message_id,
        "message": successor.turn_input.raw_user_message,
        "queue_id": successor.queue_id,
        "steer_id": successor.steer_id,
        "steer_seq": successor.steer_seq,
        "delivery_mode": successor.delivery_mode,
    }


async def write_queued_run_started(source_run_id: str, successor: QueuedSuccessor) -> None:
    """Best-effort event projection; the queue API is the durable backfill seam."""
    try:
        offset = await run_db(
            ownership.journal().allocate_event_offset, source_run_id, terminal=True
        )
        await writer.xadd_event(
            source_run_id,
            offset,
            queued_run_started_event(source_run_id, successor),
        )
    except Exception as exc:  # Redis projection must not undo the committed handoff
        logger.warning(
            "chat_run_handoff_projection_failed",
            run_id=source_run_id,
            child_run_id=successor.target.run_id,
            error=str(exc),
        )


def get_successor_run(run_id: str, *, user_id: str) -> Optional[ChatRun]:
    """Read the successor committed by the durable steering handoff."""
    with engine.SessionLocal() as db:
        source = db.get(models.ChatRun, run_id)
        if source is None or source.user_id != user_id:
            raise control.ChatRunPermissionDenied("run does not belong to user")
        successor_id = (
            db.query(ChatSteerQueueItem.applied_run_id)
            .filter(
                ChatSteerQueueItem.applied_source_run_id == run_id,
                ChatSteerQueueItem.applied_run_id != run_id,
                ChatSteerQueueItem.status == "applied",
                ChatSteerQueueItem.chat_id == source.chat_id,
                ChatSteerQueueItem.user_id == user_id,
            )
            .scalar()
        )
    return control.get_run(successor_id) if successor_id else None
