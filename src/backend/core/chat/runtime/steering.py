"""Apply queued steering while preserving ordered message and event commits."""

from __future__ import annotations

import contextvars
import time
import uuid
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import core.chat.inflight as inflight
import core.chat.runtime.handoff as handoff
import core.db.models as models
import core.runs.clock as clock
import core.runs.events.writer as writer
import core.chat.service as services_ChatService_module
from core.chat.context import now_iso
from core.infra.logging import get_logger
from core.memory.executor import run_effect
from core.runs.snapshot_json import snapshot_value


from core.chat.runtime import snapshots

logger = get_logger(__name__)


def _stable_message_id(run_id: str, steer_id: str, suffix: str = "") -> str:
    """The same steer replayed after a crash writes the same rows."""
    if not steer_id:
        return f"msg_{uuid.uuid4().hex[:16]}"
    return f"msg_{uuid.uuid5(uuid.NAMESPACE_URL, f'{run_id}:{steer_id}{suffix}').hex[:16]}"


@dataclass(frozen=True)
class _Steer:
    """One delivery of user instructions, as the steering hook injected it."""

    steer_id: str
    queue_id: str
    claim_owner: str
    seq: int
    message: str
    # A batched delivery (SteeringHook take_batch) carries several leased queue items.
    batch: List[Dict[str, Any]]
    batch_claims: List[Tuple[str, str]]
    message_id: str
    next_assistant_message_id: str
    # The segment it interrupts, when that segment has something to show.
    previous_message_id: Optional[str]

    @classmethod
    def of(cls, turn, chunk) -> "_Steer":
        steer_id = str(chunk.get("steer_id") or "")[:64]
        batch = [item for item in (chunk.get("batch") or []) if isinstance(item, dict)]
        return cls(
            steer_id=steer_id,
            queue_id=str(chunk.get("queue_id") or "")[:64],
            claim_owner=str(chunk.get("claim_owner") or "")[:160],
            seq=int(chunk.get("steer_seq") or 0),
            message=str(chunk.get("message") or "").strip(),
            batch=batch,
            batch_claims=[
                (str(item.get("queue_id") or "")[:64], str(item.get("claim_owner") or "")[:160])
                for item in batch
                if item.get("queue_id") and item.get("claim_owner")
            ],
            message_id=_stable_message_id(turn.run_id, steer_id),
            next_assistant_message_id=_stable_message_id(turn.run_id, steer_id, ":assistant"),
            previous_message_id=(
                turn.current_message_id if turn.full_response or turn.tool_calls_log else None
            ),
        )

    @property
    def claims(self) -> List[Tuple[str, str]]:
        """Every leased queue item this delivery applies."""
        if not (self.queue_id and self.claim_owner):
            return []
        return self.batch_claims or [(self.queue_id, self.claim_owner)]


def _close_segment(chat_service, turn) -> None:
    """Store the assistant text shown so far, ahead of the instruction that interrupted it."""
    snapshots._upsert_assistant(
        chat_service,
        turn,
        model_steps=snapshots._model_steps_payload(turn),
        extra_data={
            "timestamp": now_iso(),
            "is_markdown": bool(
                "\n" in turn.full_response
                or "```" in turn.full_response
                or "**" in turn.full_response
            ),
            "message_id": turn.current_message_id,
            "run_id": turn.run_id,
            "steer_segment": True,
            "duration_ms": int((time.monotonic() - turn.run_started_monotonic) * 1000),
            "segments": turn.segments.payload(),
        },
    )


def _store_instruction(chat_service, turn, steer: _Steer) -> None:
    """Persist the instruction once the middleware has actually injected it."""
    chat_service.upsert_message(
        chat_id=turn.chat_id,
        role="user",
        content=steer.message,
        message_id=steer.message_id,
        extra_data={
            "timestamp": now_iso(),
            "steer": True,
            "run_id": turn.run_id,
            "steer_id": steer.steer_id,
            "steer_queue_id": steer.queue_id or None,
            "steer_seq": steer.seq or None,
            **(
                {"steer_queue_ids": [queue_id for queue_id, _ in steer.batch_claims]}
                if steer.batch_claims
                else {}
            ),
        },
        commit=False,
    )


def _recovery_point(chat_service, turn, steer: _Steer) -> Dict[str, Any]:
    """The run's input as it stands after the steer, for a replacement worker."""
    context = writer._json_safe(dict(turn.context or {}))
    context.pop("journal_owner", None)
    context.update(
        {
            "run_id": turn.run_id,
            "message_id": steer.next_assistant_message_id,
            "chat_id": turn.chat_id,
            "user_id": turn.user_id,
        }
    )
    return {
        "kind": "chat",
        "worker_args": {
            "session_messages": handoff._persisted_history(chat_service, turn.chat_id),
            "effective_user_message": steer.message,
            "raw_user_message": steer.message,
            "context": context,
            "model_name": turn.model_name,
        },
    }


def _commit_steer(db, turn, steer: _Steer) -> None:
    """Close the segment, store the instruction and open the next segment, in that order.

    That order is what keeps a refresh from moving every mid-run user message above the
    whole assistant response. The queue acknowledgement and the exact post-steer prompt
    share the transaction: if this worker disappears before the next model snapshot, a
    replacement resumes from this context instead of losing an already-applied instruction.
    """
    from core.chat.steer_queue import SteerQueue

    owned_run = db.get(models.ChatRun, turn.run_id)
    for queue_id, claim_owner in steer.claims:
        SteerQueue.mark_applied_in_session(
            db,
            queue_id=queue_id,
            claim_owner=claim_owner,
            applied_run_id=turn.run_id,
            applied_operation_seq=int(owned_run.operation_seq or 0) + 1,
        )
    chat_service = services_ChatService_module.ChatService(db)
    if steer.previous_message_id:
        _close_segment(chat_service, turn)
    _store_instruction(chat_service, turn, steer)
    # The next segment's row exists before its first token,
    # like every other admitted turn.
    db.add(
        inflight.new_assistant_row(
            message_id=steer.next_assistant_message_id,
            chat_id=turn.chat_id,
            chat_seq=None,
            run_id=turn.run_id,
            model=turn.model_name,
            created_at=clock._utcnow(),
        )
    )
    owned_run.recovery_snapshot = snapshot_value(db, _recovery_point(chat_service, turn, steer))
    owned_run.snapshot_version = int(owned_run.snapshot_version or 0) + 1


async def _persist_steer(turn, steer: _Steer) -> None:
    # Off the event loop: the transaction rereads the whole history and can wait on a
    # row lock. The caller holds ``turn.state_lock``, so nothing changes the turn
    # meanwhile; if the worker is cancelled, the commit finishes before it unwinds.
    await run_effect(
        contextvars.copy_context().run,
        turn.journal.append_operation,
        turn.run_id,
        owner=turn.owner,
        operation_type="steer_messages_committed",
        phase="steer_committed",
        safety="side_effect_committed",
        payload={
            "steer_id": steer.steer_id,
            "queue_id": steer.queue_id or None,
            "steer_seq": steer.seq or None,
            "message_id": steer.message_id,
            "previous_assistant_message_id": steer.previous_message_id,
        },
        commit_effect=lambda db: _commit_steer(db, turn, steer),
    )


def _applied_event(turn, steer: _Steer) -> Dict[str, Any]:
    batch = {}
    if steer.batch:
        batch = {
            "steer_ids": [str(item.get("steer_id") or "") for item in steer.batch],
            "queue_ids": [queue_id for queue_id, _ in steer.batch_claims],
        }
    return {
        "type": "steer_applied",
        "chat_id": turn.chat_id,
        "run_id": turn.run_id,
        "steer_id": steer.steer_id,
        "queue_id": steer.queue_id or None,
        "steer_seq": steer.seq or None,
        **batch,
        "message": steer.message,
        "message_id": steer.message_id,
        "previous_assistant_message_id": steer.previous_message_id,
        "next_assistant_message_id": steer.next_assistant_message_id,
        "had_assistant_output": steer.previous_message_id is not None,
    }


def _start_segment(turn, message_id: str) -> None:
    """Empty the turn's display state; what streams next belongs to ``message_id``."""
    turn.current_message_id = message_id
    turn.current_chat_seq = None
    # The workflow reads this dict again when it emits the final
    # evolution/memory settlement marker, so keep that marker bound
    # to the post-steer assistant segment too.
    turn.context["message_id"] = message_id
    turn.full_response = ""
    turn.tool_calls_log = []
    turn.model_steps = []
    turn.thinking_parts.clear()
    turn.round_block = None
    turn.thinking_log.clear()
    turn.segments.reset()
    turn.metadata = {}
    try:
        from core.harness.log_context import set_current_message_id

        set_current_message_id(message_id)
    except Exception as fallback_error:  # pragma: no cover - logging must never fail a run
        from core.infra.failures import record_best_effort_failure

        record_best_effort_failure(
            "core.chat.runtime.steering:_start_segment", fallback_error
        )


async def apply_steer(turn, chunk):
    snapshots._flush_thinking(turn)
    steer = _Steer.of(turn, chunk)
    if steer.message:
        await _persist_steer(turn, steer)
        turn.latest_user_message = steer.message
    await turn.emit(_applied_event(turn, steer))
    _start_segment(turn, steer.next_assistant_message_id)
