"""Commit the answer of a run that died between its last model call and its final write."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional

from core.agent.context.model_steps import canonical_steps
from core.chat.service import ChatService
from core.chat.worker import lifecycle
from core.chat.worker.ending import handoff
from core.chat.worker.recovery.scope_check import validate_recovery_context
from core.foundation.db.models import ChatRun
from core.foundation.db.threads import run_db, run_in_session
from core.foundation.infra.logging import get_logger
from core.runs import constants as run_constants
from core.runs import control, ownership
from core.runs.events import writer
from core.runs.journal.run_journal import RecoveryDecision
from core.workspace.files.artifacts.service import persist_artifacts
from core.workspace.projects.edition import project_scope_from_context
from sqlalchemy.exc import SQLAlchemyError

logger = get_logger(__name__)


def _typed(value: Any, kind: type) -> Any:
    """A copy of *value* when the snapshot holds what this field must be, else None."""
    return kind(value) if isinstance(value, kind) else None


@dataclass(frozen=True)
class _SavedOutput:
    """The ``model_completed`` snapshot, field by field as the final write needs it."""

    content: str
    message_id: str
    model_name: Optional[str]
    thinking: Optional[List[Any]]
    tool_calls: Optional[List[Any]]
    model_steps: Optional[List[Any]]
    usage: Optional[Dict[str, Any]]
    extra_data: Dict[str, Any]
    artifacts: Optional[List[Any]]
    context: Any
    worker_args: Optional[Dict[str, Any]]

    @classmethod
    def of(cls, decision: RecoveryDecision) -> Optional["_SavedOutput"]:
        snapshot: Mapping[str, Any] = decision.snapshot or {}
        content = snapshot.get("assistant_content")
        message_id = str(snapshot.get("message_id") or decision.message_id)
        if not isinstance(content, str) or not message_id:
            return None
        model_name = snapshot.get("model_name")
        return cls(
            content=content,
            message_id=message_id,
            model_name=str(model_name) if model_name is not None else None,
            thinking=_typed(snapshot.get("thinking"), list),
            tool_calls=_typed(snapshot.get("tool_calls"), list),
            model_steps=_typed(snapshot.get("model_steps"), list),
            usage=_typed(snapshot.get("usage"), dict),
            extra_data=_typed(snapshot.get("extra_data"), dict) or {},
            artifacts=_typed(snapshot.get("artifacts"), list),
            context=snapshot.get("context"),
            worker_args=_typed(snapshot.get("worker_args"), dict),
        )

    def successor_context(self, validated: Dict[str, Any]) -> Dict[str, Any]:
        if isinstance(self.context, dict):
            return validated
        return dict((self.worker_args or {}).get("context") or {})

    def successor_model_name(self) -> Optional[str]:
        if self.model_name is not None:
            return self.model_name
        name = (self.worker_args or {}).get("model_name")
        return str(name) if name is not None else None


def _validated_context(
    db, run: Optional[ChatRun], decision: RecoveryDecision, saved: _SavedOutput
) -> Dict[str, Any]:
    """The turn's context, once both copies of it pass the credential's scope check."""

    def validate(context):
        return validate_recovery_context(
            db, run, context, user_id=decision.user_id, chat_id=decision.chat_id
        )

    context = validate(saved.context)
    if saved.worker_args is not None and "context" in saved.worker_args:
        validate(saved.worker_args["context"])
    return context


def _commit_output(
    db, run: Optional[ChatRun], decision: RecoveryDecision, saved: _SavedOutput, context
) -> Optional[handoff.QueuedSuccessor]:
    """Store the saved answer in the terminal transaction; returns the queued successor."""
    seq = run.assistant_chat_seq if run is not None else None
    ChatService(db).upsert_message(
        chat_id=decision.chat_id,
        role="assistant",
        content=saved.content,
        message_id=saved.message_id,
        chat_seq=int(seq) if seq is not None else None,
        model=saved.model_name,
        thinking=saved.thinking,
        tool_calls=saved.tool_calls,
        model_steps=canonical_steps(saved.model_steps) if saved.model_steps is not None else None,
        usage=saved.usage,
        extra_data=saved.extra_data,
        commit=False,
    )
    if saved.artifacts is not None:
        persist_artifacts(
            db,
            decision.user_id,
            decision.chat_id,
            saved.artifacts,
            scope=project_scope_from_context(context),
            commit=False,
        )
    return handoff.commit_queued_handoff_in_session(
        db,
        source_run_id=decision.run_id,
        chat_id=decision.chat_id,
        user_id=decision.user_id,
        context=saved.successor_context(context),
        model_name=saved.successor_model_name(),
    )


async def commit_recovered_chat_snapshot(decision: RecoveryDecision) -> Optional[bool]:
    """True: committed. False: the run waits for a decision. None: it is someone else's."""
    journal = ownership.journal()

    async def pause(reason: str, **owned: str) -> Optional[bool]:
        paused = await run_db(journal.needs_attention, decision.run_id, reason=reason, **owned)
        return False if paused else None

    saved = _SavedOutput.of(decision)
    if saved is None:
        return await pause("model-completed snapshot is incomplete")
    run = await run_db(control.get_run, decision.run_id)
    try:
        context = await run_in_session(_validated_context, run, decision, saved)
    except (ValueError, SQLAlchemyError):
        return await pause("agent API recovery scope is unavailable or inconsistent")
    owner = ownership.new_worker_owner(decision.run_id)
    if not await run_db(
        journal.claim,
        decision.run_id,
        owner=owner,
        lease_seconds=run_constants.RUN_LEASE_SECONDS,
    ):
        return None
    successor: Optional[handoff.QueuedSuccessor] = None

    def commit(db) -> None:
        nonlocal successor
        successor = _commit_output(db, run, decision, saved, context)

    try:
        completed = await run_db(
            journal.complete,
            decision.run_id,
            owner=owner,
            status="completed",
            usage=saved.usage,
            commit_effect=commit,
            committed_operation={
                "operation_type": "message_committed_from_snapshot",
                "phase": "message_committed",
                "safety": "side_effect_committed",
                "payload": {"message_id": saved.message_id},
            },
        )
        if completed:
            if successor is not None:
                lifecycle.start(
                    successor.target, successor.turn_input, name="chat_run_handoff_recovery"
                )
                await handoff.write_queued_run_started(decision.run_id, successor)
            await write_recovered_terminal_marker(decision.run_id, chat_id=decision.chat_id)
        return completed
    except Exception as exc:  # noqa: BLE001 - pause instead of replaying model output
        logger.error(
            "chat_run_snapshot_commit_failed",
            run_id=decision.run_id,
            error=str(exc),
            exc_info=True,
        )
        return await pause(str(exc)[:1000], owner=owner)


async def write_recovered_terminal_marker(run_id: str, *, chat_id: str) -> None:
    event = {"type": run_constants.TERMINAL_TYPE, "chat_id": chat_id, "_recovered": True}
    try:
        offset = await run_db(ownership.journal().allocate_event_offset, run_id, terminal=True)
        await writer.xadd_event(run_id, offset, event)
        await writer.expire_stream(run_id)
    except Exception as exc:  # Redis is only a projection
        logger.warning("chat_run_recovered_terminal_write_failed", run_id=run_id, error=str(exc))
