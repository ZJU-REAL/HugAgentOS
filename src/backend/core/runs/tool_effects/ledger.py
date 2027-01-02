"""The rows of one tool effect, and the two writes every transaction group shares."""

from __future__ import annotations

from datetime import datetime
from typing import Callable, Optional

from core.foundation.db.engine import SessionLocal
from core.foundation.db.models import ChatRun, ToolEffectLease, ToolEffectLedger
from core.foundation.infra.time import as_utc, utc_now
from core.runs.journal.run_journal import RunJournal
from core.runs.tool_effects import errors, types
from sqlalchemy.orm import Session, sessionmaker


def intent_from_row(row: ToolEffectLedger) -> types.ToolIntent:
    return types.ToolIntent(
        effect_id=row.effect_id,
        result_id=row.result_id,
        run_id=row.run_id,
        operation_seq=int(row.operation_seq),
        tool_name=row.tool_name,
        tool_call_id=row.tool_call_id or "",
        args_hash=row.args_hash,
        redacted_args=dict(row.redacted_args or {}),
        idempotency_key=row.idempotency_key or "",
        recovery_policy=row.recovery_policy,
        created_at=as_utc(row.created_at),
    )


def intent_query(db: Session, effect_id: str):
    return db.query(ToolEffectLedger).filter(
        ToolEffectLedger.effect_id == effect_id,
        ToolEffectLedger.event_type == "intent",
    )


def locked_lease(db: Session, effect_id: str) -> ToolEffectLease:
    return (
        db.query(ToolEffectLease)
        .filter(ToolEffectLease.effect_id == effect_id)
        .with_for_update()
        .one()
    )


def terminal_row(db: Session, effect_id: str) -> Optional[ToolEffectLedger]:
    return (
        db.query(ToolEffectLedger)
        .filter(ToolEffectLedger.terminal_effect_id == effect_id)
        .one_or_none()
    )


def decision_from_terminal(
    intent: types.ToolIntent, terminal: ToolEffectLedger
) -> types.IntentDecision:
    if terminal.event_type == "unknown_outcome":
        return types.IntentDecision("unknown", intent, result_state="unknown")
    return types.IntentDecision(
        "known",
        intent,
        terminal.result_payload,
        "success" if terminal.event_type == "result" else "error",
    )


def recovery_claimed(recovery_policy: str) -> types.EffectEvent:
    """The event of a worker or the recovery sweep taking over an intent without a result."""
    return types.EffectEvent(
        event_type="recovery_claim",
        operation_type="tool_effect_recovery_claimed",
        phase=f"tool_intent_{recovery_policy}",
        safety=recovery_policy,
    )


class EffectLedger:
    """Short synchronous transactions on one database; the groups build on it."""

    def __init__(
        self,
        session_factory: sessionmaker = SessionLocal,
        *,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self.sessions = session_factory
        self._clock = clock
        self._runs = RunJournal(session_factory, clock=clock)

    def append_event(
        self,
        db: Session,
        run: ChatRun,
        intent: ToolEffectLedger,
        event: types.EffectEvent,
        *,
        owner: str,
    ) -> None:
        receipt = self._runs.append_locked(
            db,
            run,
            owner=owner,
            operation_type=event.operation_type,
            phase=event.phase,
            safety=event.safety,
            payload={"effect_id": intent.effect_id, "result_id": intent.result_id},
        )
        db.add(
            ToolEffectLedger(
                effect_id=intent.effect_id,
                result_id=intent.result_id,
                run_id=intent.run_id,
                operation_seq=receipt.operation_seq,
                event_type=event.event_type,
                tool_name=intent.tool_name,
                tool_call_id=intent.tool_call_id,
                args_hash=intent.args_hash,
                redacted_args=intent.redacted_args,
                recovery_policy=intent.recovery_policy,
                result_payload=event.result,
                error_message=event.error,
                terminal_effect_id=intent.effect_id if event.terminal else None,
            )
        )

    def mark_unknown_locked(
        self,
        db: Session,
        run: ChatRun,
        intent: ToolEffectLedger,
        lease: ToolEffectLease,
        *,
        owner: str,
        claim_owner: str,
        reason: str,
    ) -> None:
        if terminal_row(db, intent.effect_id) is not None:
            return
        if lease.run_owner != owner or lease.claim_owner != claim_owner:
            raise errors.ToolEffectLeaseLost(intent.effect_id)
        unknown = types.EffectEvent(
            "unknown_outcome",
            "tool_outcome_unknown",
            phase="needs_attention",
            safety="manual_review",
            error=reason,
            terminal=True,
        )
        self.append_event(db, run, intent, unknown, owner=owner)
        now = self._clock()
        run.status, run.failure_reason, run.lease_owner, run.lease_expires_at, run.updated_at = (
            "needs_attention",
            reason,
            None,
            None,
            now,
        )
        lease.claim_owner, lease.lease_expires_at, lease.updated_at = None, None, now
