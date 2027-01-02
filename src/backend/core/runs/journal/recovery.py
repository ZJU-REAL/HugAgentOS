"""Classify orphaned runs without replaying uncertain side effects."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Mapping, Optional

from core.foundation.db.models import ChatRun
from core.foundation.infra.time import as_utc
from core.runs.constants import (
    LIVE_STATUSES,
    RECOVERABLE_PRE_MODEL_PHASES,
    RECOVERABLE_TOOL_PHASES,
    RUN_LEASE_SECONDS,
    SAFE_STOP_ORPHAN_KINDS,
    WORKFLOW_KINDS,
)
from core.runs.journal.lifecycle import RunLifecycle, release_fences
from core.runs.journal.types import RecoveryDecision
from sqlalchemy import or_
from sqlalchemy.orm import Session, undefer

_OWNER = "system:recovery"


def _claimable_orphans(db: Session, now: datetime) -> list[ChatRun]:
    return (
        db.query(ChatRun)
        .options(undefer(ChatRun.recovery_snapshot))
        .filter(
            ChatRun.status.in_(LIVE_STATUSES),
            or_(
                ChatRun.lease_owner.is_(None),
                ChatRun.lease_expires_at.is_(None),
                ChatRun.lease_expires_at <= now,
            ),
        )
        .order_by(ChatRun.created_at, ChatRun.run_id)
        .with_for_update(skip_locked=True)
        .all()
    )


def _chat_verdict(
    phase: str, safety: Optional[str], *, has_snapshot: bool
) -> tuple[str, Optional[str]]:
    """What to do with an orphaned chat turn, and why when that is to ask a person."""
    if phase == "legacy_unrecoverable":
        return "needs_attention", "legacy live run has no durable recovery snapshot"
    if phase == "message_committed":
        return "completed", None
    if phase == "tool_result_unknown" or safety == "unknown_side_effect":
        return "needs_attention", "unknown tool result requires recovery decision"
    if phase in RECOVERABLE_TOOL_PHASES:
        # We can recover the exact adapter call, but AgentScope's
        # provider-neutral continuation cursor is not durable yet.
        # Re-running the original prompt could produce a new tool
        # call id and duplicate the side effect, so stop safely.
        return "needs_attention", (
            "tool effect was recovered, but exact model continuation "
            "is unavailable; automatic prompt replay is unsafe"
        )
    if phase == "model_completed" and has_snapshot:
        return "resume_from_snapshot", None
    if phase == "model_inflight":
        return "needs_attention", "model outcome is unknown; automatic replay is unsafe"
    if phase not in RECOVERABLE_PRE_MODEL_PHASES:
        return "needs_attention", f"unsupported recovery phase: {phase}"
    return "resume", None


class RunRecovery(RunLifecycle):
    def recover(self) -> list[RecoveryDecision]:
        """Classify claimable orphans from the last committed DB safe point."""
        now = self._clock()
        decisions: list[RecoveryDecision] = []
        with self.sessions() as db:
            for row in _claimable_orphans(db, now):
                snapshot = dict(row.recovery_snapshot or {})
                phase = str(row.run_phase or "accepted")
                action = self._settle_orphan(db, row, phase, snapshot, now)
                if action is None:
                    continue
                decisions.append(
                    RecoveryDecision(
                        run_id=row.run_id,
                        chat_id=row.chat_id,
                        user_id=row.user_id,
                        message_id=row.message_id,
                        action=action,
                        phase=phase,
                        snapshot=snapshot,
                        request_payload=dict(row.request_payload or {}),
                    )
                )
            db.commit()
        return decisions

    def _settle_orphan(
        self, db: Session, row: ChatRun, phase: str, snapshot: Mapping[str, Any], now: datetime
    ) -> Optional[str]:
        """Journal this orphan's verdict and return it; None leaves the run to someone else."""
        kind = snapshot.get("kind")
        # Accepted, and its worker (perhaps in another process) is about to claim it.
        just_accepted = row.lease_owner is None and as_utc(row.created_at) > as_utc(
            now
        ) - timedelta(seconds=RUN_LEASE_SECONDS)
        if kind in SAFE_STOP_ORPHAN_KINDS:
            if just_accepted:
                return None
            self.append_needs_attention(
                db,
                row,
                owner=_OWNER,
                reason=f"{kind} worker disappeared; owner-specific retry is required",
            )
            row.lease_owner = None
            row.lease_expires_at = None
            return "needs_attention"
        if kind != "chat" and row.writer_slot == "main" and phase == "accepted":
            if just_accepted:
                return None
            self._fail_unprepared(db, row, now)
            return "failed"
        if kind != "chat" and (
            phase != "legacy_unrecoverable"
            or (row.request_payload or {}).get("kind") in WORKFLOW_KINDS
        ):
            return None
        return self._settle_chat_turn(db, row, phase, now, has_snapshot=bool(snapshot))

    def _fail_unprepared(self, db: Session, row: ChatRun, now: datetime) -> None:
        reason = "server restarted before the accepted run was prepared"
        self.append_locked(
            db,
            row,
            owner=_OWNER,
            operation_type="run_failed",
            phase="failed",
            safety="terminal",
            payload={"reason": reason},
        )
        row.status = "failed"
        row.failure_reason = reason
        row.error_message = reason
        row.completed_at = now
        release_fences(row, now)

    def _settle_chat_turn(
        self, db: Session, row: ChatRun, phase: str, now: datetime, *, has_snapshot: bool
    ) -> str:
        action, reason = _chat_verdict(phase, row.last_operation_safety, has_snapshot=has_snapshot)
        if action == "completed":
            self.append_locked(
                db,
                row,
                owner=_OWNER,
                operation_type="recovered_after_message_commit",
                phase="completed",
                safety="terminal",
                payload=None,
            )
            row.status = "completed"
            row.completed_at = now
        elif reason is not None:
            self.append_needs_attention(db, row, owner=_OWNER, reason=reason)
        if action in {"completed", "needs_attention"}:
            release_fences(row, now)
        return action
