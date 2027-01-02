"""Record tool intents and decide whether a call may run."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Mapping, Optional

from core.foundation.db.models import ChatRun, ToolEffectLease, ToolEffectLedger
from core.foundation.infra.time import as_utc
from core.runs.constants import LIVE_STATUSES, NEVER_REPLAY_REASON, RECOVERY_POLICIES
from core.runs.journal.types import RunLeaseLost, RunNotFound
from core.runs.tool_effects import arguments, errors, types
from core.runs.tool_effects.ledger import (
    EffectLedger,
    decision_from_terminal,
    intent_from_row,
    locked_lease,
    recovery_claimed,
    terminal_row,
)
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

# Attempts to admit an intent while the database reports a conflict or a lock timeout.
_ADMIT_ATTEMPTS = 5


def _key_recorded(db: Session, key: str) -> bool:
    recorded = db.query(ToolEffectLedger.event_id).filter(ToolEffectLedger.idempotency_key == key)
    return recorded.first() is not None


def _effect_key(call: types.ToolCall, principal: str) -> str:
    # Only a declared key spans calls. A tool's own ``request_id`` argument is data, often
    # the id being asked about, and asking twice must run twice.
    explicit_key = call.idempotency_key or str(call.args.get("idempotency_key") or "").strip()
    return arguments.resolved_idempotency_key(
        run_id=call.run_id,
        principal_scope=principal,
        tool_name=call.tool_name,
        tool_call_id=call.tool_call_id,
        explicit_key=explicit_key,
    )


@dataclass(frozen=True)
class _Attempt:
    """A call that asks to run under one claim."""

    call: types.ToolCall
    claim_owner: str
    recovery_policy: str
    lease_seconds: int
    args_hash: str
    redacted_args: Mapping[str, Any]

    def lease_until(self, now: datetime) -> datetime:
        return now + timedelta(seconds=max(1, self.lease_seconds))


class IntentTransactions(EffectLedger):
    def begin_intent(
        self,
        call: types.ToolCall,
        *,
        claim_owner: str,
        recovery_policy: str,
        lease_seconds: int = 300,
    ) -> types.IntentDecision:
        """Commit the intent and claim it for ``claim_owner`` in one transaction.

        An ``execute`` or ``reconcile`` decision always means the claim already
        holds a lease for ``lease_seconds`` from now, checked under the owned-run
        lock with no terminal row, so the caller can invoke the tool directly.
        """
        if recovery_policy not in RECOVERY_POLICIES:
            raise ValueError(f"invalid recovery policy: {recovery_policy}")
        _canonical, args_hash, redacted = arguments.canonical_tool_args(call.args)
        attempt = _Attempt(
            call, claim_owner, recovery_policy, lease_seconds, args_hash, dict(redacted)
        )
        key: Optional[str] = None
        attempts_left = _ADMIT_ATTEMPTS
        while True:
            attempts_left -= 1
            try:
                with self.sessions() as db:
                    run, lease_lost, principal = self._calling_run(db, call)
                    key = _effect_key(call, principal)
                    # Asked under the run lock, so a concurrent first use of the key is seen. A
                    # known key is answered from its own rows: a terminal replay does not need
                    # this lease.
                    known = _key_recorded(db, key)
                    if not known:
                        if lease_lost is not None:
                            raise lease_lost
                        return self._record_intent(db, run, key, attempt)
                return self._existing_decision(key, attempt)
            except errors.ToolEffectError:
                raise
            except (IntegrityError, OperationalError) as exc:
                if key is not None:
                    with self.sessions() as db:
                        known = _key_recorded(db, key)
                    if known:
                        return self._existing_decision(key, attempt)
                if not attempts_left:
                    raise errors.ToolIntentCommitError(str(exc)) from exc
            except Exception as exc:  # noqa: BLE001
                raise errors.ToolIntentCommitError(str(exc)) from exc

    def _calling_run(
        self, db: Session, call: types.ToolCall
    ) -> tuple[Optional[ChatRun], Optional[RunLeaseLost], str]:
        """The run locked under its lease (or why the lease is gone), and the run's user."""
        try:
            run = self._runs.locked_owned_run(db, call.run_id, call.owner)
        except RunNotFound as exc:
            raise errors.ToolIntentCommitError(f"run does not exist: {call.run_id}") from exc
        except RunLeaseLost as exc:
            user_id = db.query(ChatRun.user_id).filter(ChatRun.run_id == call.run_id).scalar()
            return None, exc, str(user_id)
        return run, None, str(run.user_id)

    def _record_intent(
        self, db: Session, run: ChatRun, key: str, attempt: _Attempt
    ) -> types.IntentDecision:
        call, policy = attempt.call, attempt.recovery_policy
        effect_id = f"eff_{uuid.uuid4().hex}"
        result_id = f"toolres_{uuid.uuid4().hex}"
        receipt = self._runs.append_locked(
            db,
            run,
            owner=call.owner,
            operation_type="tool_intent_committed",
            phase=f"tool_intent_{policy}",
            safety=policy,
            payload={
                "effect_id": effect_id,
                "result_id": result_id,
                "tool_name": call.tool_name,
                "tool_call_id": call.tool_call_id,
                "args_hash": attempt.args_hash,
            },
        )
        row = ToolEffectLedger(
            effect_id=effect_id,
            result_id=result_id,
            run_id=call.run_id,
            operation_seq=receipt.operation_seq,
            event_type="intent",
            tool_name=call.tool_name,
            tool_call_id=call.tool_call_id,
            args_hash=attempt.args_hash,
            redacted_args=attempt.redacted_args,
            idempotency_key=key,
            recovery_policy=policy,
        )
        now = self._clock()
        db.add(row)
        db.add(
            ToolEffectLease(
                effect_id=effect_id,
                run_id=call.run_id,
                run_owner=call.owner,
                claim_owner=attempt.claim_owner,
                lease_expires_at=attempt.lease_until(now),
                updated_at=now,
            )
        )
        run.updated_at = now
        db.flush()
        # Read before the commit expires the row, or it would be selected again.
        intent = intent_from_row(row)
        db.commit()
        return types.IntentDecision("execute", intent)

    def _existing_decision(self, key: str, attempt: _Attempt) -> types.IntentDecision:
        """What an intent recorded earlier under *key* means for this call."""
        call = attempt.call
        with self.sessions() as db:
            row = db.query(ToolEffectLedger).filter(ToolEffectLedger.idempotency_key == key).one()
            if row.tool_name != call.tool_name or row.args_hash != attempt.args_hash:
                raise errors.ToolIdempotencyConflict(
                    "idempotency_key already belongs to different tool arguments"
                )
            intent = intent_from_row(row)
            caller_run = db.get(ChatRun, call.run_id)
            original_run = db.get(ChatRun, intent.run_id)
            if caller_run is None or original_run is None:
                raise errors.ToolIntentCommitError(f"run does not exist: {call.run_id}")
            if original_run.user_id != caller_run.user_id:
                raise errors.ToolIdempotencyConflict(
                    "idempotency_key belongs to a different principal"
                )

            terminal = terminal_row(db, intent.effect_id)
            own_intent = intent.run_id == call.run_id
            if terminal is not None and own_intent:
                return decision_from_terminal(intent, terminal)
            now, expiry = as_utc(self._clock()), as_utc(caller_run.lease_expires_at)
            if (
                caller_run.status not in LIVE_STATUSES
                or caller_run.lease_owner != call.owner
                or expiry is None
                or expiry <= now
            ):
                raise errors.ToolIntentCommitError(f"run lease is not owned: {call.run_id}")
            if terminal is not None:
                return decision_from_terminal(intent, terminal)
            if not own_intent:
                return types.IntentDecision("wait", intent)
            return self._resume_intent(db, row, intent, attempt)

    def _resume_intent(
        self, db: Session, row: ToolEffectLedger, intent: types.ToolIntent, attempt: _Attempt
    ) -> types.IntentDecision:
        """Continue this run's own unfinished intent, unless another claim still works on it."""
        run_owner, claim_owner = attempt.call.owner, attempt.claim_owner
        lease = locked_lease(db, intent.effect_id)
        run = self._runs.locked_owned_run(db, intent.run_id, run_owner)
        if (terminal := terminal_row(db, intent.effect_id)) is not None:
            return decision_from_terminal(intent, terminal)
        action = "reconcile" if intent.recovery_policy == "reconcile" else "execute"
        now = self._clock()
        expiry = as_utc(lease.lease_expires_at)
        if lease.run_owner == run_owner and expiry is not None and expiry > as_utc(now):
            if lease.claim_owner != claim_owner:
                return types.IntentDecision("wait", intent)
            lease.lease_expires_at = attempt.lease_until(now)
            lease.updated_at = now
            db.commit()
            return types.IntentDecision(action, intent)

        taken = (
            db.query(ToolEffectLease)
            .filter(
                ToolEffectLease.effect_id == intent.effect_id,
                ToolEffectLease.run_owner == lease.run_owner,
                ToolEffectLease.claim_owner == lease.claim_owner,
                ToolEffectLease.lease_expires_at == lease.lease_expires_at,
                or_(
                    ToolEffectLease.lease_expires_at.is_(None),
                    ToolEffectLease.lease_expires_at <= now,
                ),
            )
            .update(
                {
                    ToolEffectLease.run_owner: run_owner,
                    ToolEffectLease.claim_owner: claim_owner,
                    ToolEffectLease.lease_expires_at: attempt.lease_until(now),
                    ToolEffectLease.updated_at: now,
                },
                synchronize_session=False,
            )
        )
        if not taken:
            db.rollback()
            return types.IntentDecision("wait", intent)
        db.expire_all()
        lease = db.get(ToolEffectLease, intent.effect_id)
        self.append_event(db, run, row, recovery_claimed(intent.recovery_policy), owner=run_owner)
        if intent.recovery_policy == "never_replay":
            self.mark_unknown_locked(
                db,
                run,
                row,
                lease,
                owner=run_owner,
                claim_owner=claim_owner,
                reason=NEVER_REPLAY_REASON,
            )
            action = "unknown"
        db.commit()
        return types.IntentDecision(action, intent)
