"""Commit tool results or mark their outcome unknown."""

from __future__ import annotations

from typing import Any, Optional

from core.foundation.db.models import ToolEffectLease, ToolEffectLedger
from core.foundation.infra.time import as_utc
from core.runs.tool_effects import errors, types
from core.runs.tool_effects.ledger import (
    EffectLedger,
    decision_from_terminal,
    intent_from_row,
    intent_query,
    locked_lease,
    terminal_row,
)
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, aliased

_SENTINEL = object()


def _existing_terminal_result(db: Session, effect_id: str) -> Any:
    terminal = terminal_row(db, effect_id)
    if terminal is None:
        return _SENTINEL
    if terminal.event_type == "unknown_outcome":
        raise errors.ToolOutcomeUnknown(effect_id)
    return terminal.result_payload


class ResultTransactions(EffectLedger):
    def _commit_result_locked(
        self,
        db: Session,
        intent: ToolEffectLedger,
        lease: ToolEffectLease,
        *,
        owner: str,
        result: Any,
        failed: bool,
        reconciled: bool,
    ) -> Any:
        if (existing := _existing_terminal_result(db, intent.effect_id)) is not _SENTINEL:
            return existing
        if lease.run_owner != owner:
            raise errors.ToolEffectLeaseLost(intent.effect_id)
        run = self._runs.locked_owned_run(db, intent.run_id, owner)
        committed = types.EffectEvent(
            "failure" if failed else "result",
            "tool_failure_committed" if failed else "tool_result_committed",
            phase="tool_result_committed",
            safety="reconciled" if reconciled else intent.recovery_policy,
            result=result, error=str(result)[:4000] if failed else None, terminal=True,
        )
        self.append_event(db, run, intent, committed, owner=owner)
        now = self._clock()
        lease.claim_owner, lease.lease_expires_at, lease.updated_at = None, None, now
        run.updated_at = now
        return result


    def commit_result(
        self,
        effect_id: str,
        *,
        run_owner: str,
        claim_owner: str,
        result: Any,
        failed: bool = False,
        reconciled: bool = False,
        _conflict_retries: int = 4,
    ) -> Any:
        with self.sessions() as db:
            # Everything up to the commit may wait for a row lock and time out. The tool has
            # already run, so a timeout is retried rather than reported as an unknown outcome.
            try:
                intent = intent_query(db, effect_id).one()
                # Whether a result already exists is asked once, under the lease lock: below when
                # this claim is over, else by the commit itself.
                lease = locked_lease(db, effect_id)
                now, lease_expiry = as_utc(self._clock()), as_utc(lease.lease_expires_at)
                if (
                    lease.run_owner != run_owner or lease.claim_owner != claim_owner
                    or lease_expiry is None or now is None or lease_expiry <= now
                ):
                    if (existing := _existing_terminal_result(db, effect_id)) is not _SENTINEL:
                        return existing
                    raise errors.ToolEffectLeaseLost(effect_id)
                value = self._commit_result_locked(
                    db, intent, lease, owner=run_owner, result=result, failed=failed, reconciled=reconciled,
                )
                db.commit()
                return value
            except (IntegrityError, OperationalError) as exc:
                db.rollback()
                conflict = exc
        if (terminal := self.terminal_decision(effect_id)) is not None:
            if terminal.action == "unknown":
                raise errors.ToolOutcomeUnknown(effect_id)
            return terminal.result
        if _conflict_retries > 0:
            return self.commit_result(
                effect_id, run_owner=run_owner, claim_owner=claim_owner, result=result,
                failed=failed, reconciled=reconciled, _conflict_retries=_conflict_retries - 1,
            )
        raise errors.ToolEffectError(str(conflict)) from conflict


    def mark_unknown(
        self, effect_id: str, *, owner: str, claim_owner: str, reason: str, release_writer: bool = False,
    ) -> None:
        """``release_writer``: the caller is recovery, so no worker is left to free the chat."""
        with self.sessions() as db:
            lease = locked_lease(db, effect_id)
            intent = intent_query(db, effect_id).one()
            run = self._runs.locked_owned_run(db, intent.run_id, owner)
            self.mark_unknown_locked(db, run, intent, lease, owner=owner, claim_owner=claim_owner, reason=reason)
            if release_writer:
                run.writer_slot = None
            db.commit()


    def terminal_decision(self, effect_id: str) -> Optional[types.IntentDecision]:
        with self.sessions() as db:
            intent = intent_query(db, effect_id).one_or_none()
            if intent is None:
                return None
            terminal = terminal_row(db, effect_id)
            return decision_from_terminal(intent_from_row(intent), terminal) if terminal is not None else None


    def pending_effect_ids(self) -> list[str]:
        # A settled effect's lease has no expiry, so the lease index finds the few open ones
        # without reading the ledger, which holds a week of every tool call.
        with self.sessions() as db:
            terminal = aliased(ToolEffectLedger)
            rows = (
                db.query(ToolEffectLedger.effect_id)
                .join(ToolEffectLease, ToolEffectLease.effect_id == ToolEffectLedger.effect_id)
                .filter(
                    ToolEffectLease.lease_expires_at.isnot(None),
                    ToolEffectLedger.event_type == "intent",
                    ~db.query(terminal.event_id).filter(terminal.terminal_effect_id == ToolEffectLedger.effect_id).exists(),
                )
                .order_by(ToolEffectLedger.created_at, ToolEffectLedger.event_id)
                .all()
            )
            return [row.effect_id for row in rows]
