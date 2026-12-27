"""Classify orphaned runs without replaying uncertain side effects."""

from __future__ import annotations

from datetime import timedelta
from functools import partial

from core.db.models import ChatRun
from core.runs.constants import LIVE_STATUSES, NON_CHAT_RUN_KINDS, RECOVERABLE_PRE_MODEL_PHASES, RECOVERABLE_TOOL_PHASES, RUN_LEASE_SECONDS, SAFE_STOP_ORPHAN_KINDS
from core.infra.time import as_utc
from core.runs.journal_domain import RecoveryDecision
from sqlalchemy import or_
from sqlalchemy.orm import undefer


class RunRecovery:
    def recover(self) -> list[RecoveryDecision]:
        """Classify claimable orphans from the last committed DB safe point."""
        now = self._clock()
        accepted_before = as_utc(now) - timedelta(seconds=RUN_LEASE_SECONDS)
        decisions: list[RecoveryDecision] = []
        with self._sessions() as db:
            rows = (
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
            for row in rows:
                snapshot = dict(row.recovery_snapshot or {})
                request_payload = dict(row.request_payload or {})
                phase = str(row.run_phase or "accepted")
                legacy_unrecoverable = (
                    phase == "legacy_unrecoverable"
                    and request_payload.get("kind") not in NON_CHAT_RUN_KINDS
                )
                snapshot_kind = snapshot.get("kind")
                # Accepted, and its worker (perhaps in another process) is about to claim it.
                just_accepted = row.lease_owner is None and as_utc(row.created_at) > accepted_before
                decision = partial(
                    RecoveryDecision,
                    row.run_id,
                    row.chat_id,
                    row.user_id,
                    row.message_id,
                    phase=phase,
                    snapshot=snapshot,
                    request_payload=request_payload,
                )
                if snapshot_kind in SAFE_STOP_ORPHAN_KINDS:
                    if just_accepted:
                        continue
                    self._append_needs_attention(
                        db,
                        row,
                        owner="system:recovery",
                        reason=f"{snapshot_kind} worker disappeared; owner-specific retry is required",
                    )
                    row.lease_owner = None
                    row.lease_expires_at = None
                    decisions.append(decision("needs_attention"))
                    continue
                if snapshot_kind != "chat" and row.writer_slot == "main" and phase == "accepted":
                    if just_accepted:
                        continue
                    reason = "server restarted before the accepted run was prepared"
                    self._append_locked(
                        db,
                        row,
                        owner="system:recovery",
                        operation_type="run_failed",
                        phase="failed",
                        safety="terminal",
                        payload={"reason": reason},
                    )
                    row.status = "failed"
                    row.failure_reason = reason
                    row.error_message = reason
                    row.completed_at = now
                    row.lease_owner = None
                    row.lease_expires_at = None
                    row.writer_slot = None
                    row.updated_at = now
                    decisions.append(decision("failed"))
                    continue
                if snapshot_kind != "chat" and not legacy_unrecoverable:
                    continue
                action = "resume"
                attention_reason = None
                if legacy_unrecoverable:
                    attention_reason = "legacy live run has no durable recovery snapshot"
                elif phase == "message_committed":
                    action = "completed"
                    self._append_locked(
                        db,
                        row,
                        owner="system:recovery",
                        operation_type="recovered_after_message_commit",
                        phase="completed",
                        safety="terminal",
                        payload=None,
                    )
                    row.status = "completed"
                    row.completed_at = now
                elif (
                    phase == "tool_result_unknown"
                    or row.last_operation_safety == "unknown_side_effect"
                ):
                    attention_reason = "unknown tool result requires recovery decision"
                elif phase in RECOVERABLE_TOOL_PHASES:
                    # We can recover the exact adapter call, but AgentScope's
                    # provider-neutral continuation cursor is not durable yet.
                    # Re-running the original prompt could produce a new tool
                    # call id and duplicate the side effect, so stop safely.
                    attention_reason = (
                        "tool effect was recovered, but exact model continuation "
                        "is unavailable; automatic prompt replay is unsafe"
                    )
                elif phase == "model_completed" and snapshot:
                    action = "resume_from_snapshot"
                elif phase == "model_inflight":
                    attention_reason = "model outcome is unknown; automatic replay is unsafe"
                elif phase not in RECOVERABLE_PRE_MODEL_PHASES:
                    attention_reason = f"unsupported recovery phase: {phase}"

                if attention_reason is not None:
                    action = "needs_attention"
                    self._append_needs_attention(
                        db, row, owner="system:recovery", reason=attention_reason
                    )
                if action in {"completed", "needs_attention"}:
                    row.lease_owner = None
                    row.lease_expires_at = None
                    row.writer_slot = None
                    row.updated_at = now
                decisions.append(decision(action))
            db.commit()
        return decisions
