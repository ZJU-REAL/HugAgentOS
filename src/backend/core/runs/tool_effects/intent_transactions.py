"""Record tool intents and decide whether a call may run."""
from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any, Mapping, Optional

from core.db.models import ChatRun, ToolEffectLease, ToolEffectLedger
from core.infra.time import as_utc
from core.runs.constants import LIVE_STATUSES, RECOVERY_POLICIES
from core.runs.journal_domain import RunLeaseLost, RunNotFound
from core.runs.tool_effects import arguments, errors, types
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session


def intent_from_row(row: ToolEffectLedger) -> types.ToolIntent:
    return types.ToolIntent(
        effect_id=row.effect_id, result_id=row.result_id, run_id=row.run_id,
        operation_seq=int(row.operation_seq), tool_name=row.tool_name,
        tool_call_id=row.tool_call_id or "", args_hash=row.args_hash,
        redacted_args=dict(row.redacted_args or {}), idempotency_key=row.idempotency_key or "",
        recovery_policy=row.recovery_policy, created_at=as_utc(row.created_at),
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
    return db.query(ToolEffectLedger).filter(ToolEffectLedger.terminal_effect_id == effect_id).one_or_none()


def decision_from_terminal(intent: types.ToolIntent, terminal: ToolEffectLedger) -> types.IntentDecision:
    if terminal.event_type == "unknown_outcome":
        return types.IntentDecision("unknown", intent, result_state="unknown")
    return types.IntentDecision(
        "known", intent, terminal.result_payload,
        "success" if terminal.event_type == "result" else "error",
    )


def validate_identity(row: ToolEffectLedger, *, tool_name: str, args_hash: str) -> None:
    if row.tool_name != tool_name or row.args_hash != args_hash:
        raise errors.ToolIdempotencyConflict("idempotency_key already belongs to different tool arguments")


def _has_idempotency_key(db: Session, key: str) -> bool:
    return db.query(ToolEffectLedger.event_id).filter(ToolEffectLedger.idempotency_key == key).first() is not None


def existing_decision(
    self,
    *,
    key: str,
    caller_run_id: str,
    run_owner: str,
    claim_owner: str,
    tool_name: str,
    args_hash: str,
    lease_seconds: int,
) -> types.IntentDecision:
    with self._sessions() as db:
        intent_row = db.query(ToolEffectLedger).filter(ToolEffectLedger.idempotency_key == key).one()
        self._validate_identity(intent_row, tool_name=tool_name, args_hash=args_hash)
        intent = self._intent_from_row(intent_row)
        caller_run, original_run = db.get(ChatRun, caller_run_id), db.get(ChatRun, intent.run_id)
        if caller_run is None or original_run is None:
            raise errors.ToolIntentCommitError(f"run does not exist: {caller_run_id}")
        if original_run.user_id != caller_run.user_id:
            raise errors.ToolIdempotencyConflict("idempotency_key belongs to a different principal")

        terminal = self._terminal_row(db, intent.effect_id)
        if terminal is not None and caller_run_id == intent.run_id:
            return self._decision_from_terminal(intent, terminal)
        now, caller_expiry = as_utc(self._clock()), as_utc(caller_run.lease_expires_at)
        if (
            caller_run.status not in LIVE_STATUSES
            or caller_run.lease_owner != run_owner
            or caller_expiry is None or now is None or caller_expiry <= now
        ):
            raise errors.ToolIntentCommitError(f"run lease is not owned: {caller_run_id}")
        if terminal is not None:
            return self._decision_from_terminal(intent, terminal)
        if intent.run_id != caller_run_id:
            return types.IntentDecision("wait", intent)

        lease = locked_lease(db, intent.effect_id)
        run = self._runs._locked_owned_run(db, caller_run_id, run_owner)
        if (terminal := self._terminal_row(db, intent.effect_id)) is not None:
            return self._decision_from_terminal(intent, terminal)
        action = "reconcile" if intent.recovery_policy == "reconcile" else "execute"
        lease_expiry = as_utc(lease.lease_expires_at)
        if (
            lease.run_owner == run_owner
            and lease_expiry is not None
            and lease_expiry > now
        ):
            if lease.claim_owner == claim_owner:
                lease.lease_expires_at = self._clock() + timedelta(seconds=max(1, lease_seconds))
                lease.updated_at = self._clock()
                db.commit()
                return types.IntentDecision(action, intent)
            return types.IntentDecision("wait", intent)

        clock_now = self._clock()
        affected = (
            db.query(ToolEffectLease)
            .filter(
                ToolEffectLease.effect_id == intent.effect_id,
                ToolEffectLease.run_owner == lease.run_owner,
                ToolEffectLease.claim_owner == lease.claim_owner,
                ToolEffectLease.lease_expires_at == lease.lease_expires_at,
                or_(ToolEffectLease.lease_expires_at.is_(None), ToolEffectLease.lease_expires_at <= clock_now),
            )
            .update(
                {
                    ToolEffectLease.run_owner: run_owner,
                    ToolEffectLease.claim_owner: claim_owner,
                    ToolEffectLease.lease_expires_at: clock_now + timedelta(seconds=max(1, lease_seconds)),
                    ToolEffectLease.updated_at: clock_now,
                },
                synchronize_session=False,
            )
        )
        if not affected:
            db.rollback()
            return types.IntentDecision("wait", intent)
        db.expire_all()
        lease = db.get(ToolEffectLease, intent.effect_id)
        self._append_event(
            db, run, intent_row, owner=run_owner, event_type="recovery_claim",
            operation_type="tool_effect_recovery_claimed",
            phase=f"tool_intent_{intent.recovery_policy}", safety=intent.recovery_policy,
        )
        if intent.recovery_policy == "never_replay":
            self._mark_unknown_locked(
                db, run, intent_row, lease, owner=run_owner, claim_owner=claim_owner,
                reason="non-replayable tool intent has no committed result",
            )
            db.commit()
            return types.IntentDecision("unknown", intent)
        db.commit()
        return types.IntentDecision(action, intent)


def begin_intent(
    self,
    *,
    run_id: str,
    owner: str,
    claim_owner: str,
    tool_call_id: str,
    tool_name: str,
    args: Mapping[str, Any],
    recovery_policy: str,
    idempotency_key: Optional[str] = None,
    lease_seconds: int = 300,
    _conflict_retries: int = 4,
) -> types.IntentDecision:
    """Commit the intent and claim it for ``claim_owner`` in one transaction.

    An ``execute`` or ``reconcile`` decision always means the claim already
    holds a lease for ``lease_seconds`` from now, checked under the owned-run
    lock with no terminal row, so the caller can invoke the tool directly.
    """
    if recovery_policy not in RECOVERY_POLICIES:
        raise ValueError(f"invalid recovery policy: {recovery_policy}")
    _canonical, args_hash, redacted = arguments.canonical_tool_args(args)
    # Only a declared key spans calls. A tool's own ``request_id`` argument is data, often
    # the id being asked about, and asking twice must run twice.
    explicit_key = idempotency_key or str(args.get("idempotency_key") or "").strip()

    def existing(key: str) -> types.IntentDecision:
        return self._existing_decision(
            key=key,
            caller_run_id=run_id,
            run_owner=owner,
            claim_owner=claim_owner,
            tool_name=tool_name,
            args_hash=args_hash,
            lease_seconds=lease_seconds,
        )

    key: Optional[str] = None

    def admit() -> Optional[types.IntentDecision]:
        """The new intent's decision, or None when its key is already recorded."""
        nonlocal key
        with self._sessions() as db:
            try:
                run = self._runs._locked_owned_run(db, run_id, owner)
                lease_lost, user_id = None, run.user_id
            except RunNotFound as exc:
                raise errors.ToolIntentCommitError(f"run does not exist: {run_id}") from exc
            except RunLeaseLost as exc:
                lease_lost = exc
                user_id = db.query(ChatRun.user_id).filter(ChatRun.run_id == run_id).scalar()
            key = arguments.resolved_idempotency_key(
                run_id=run_id,
                principal_scope=str(user_id),
                tool_name=tool_name,
                tool_call_id=tool_call_id,
                explicit_key=explicit_key,
            )
            # Asked under the run lock, so a concurrent first use of the key is seen. A known
            # key is answered from its own rows: a terminal replay does not need this lease.
            if _has_idempotency_key(db, key):
                return None
            if lease_lost is not None:
                raise lease_lost
            effect_id = f"eff_{uuid.uuid4().hex}"
            result_id = f"toolres_{uuid.uuid4().hex}"
            receipt = self._runs._append_locked(
                db, run, owner=owner, operation_type="tool_intent_committed",
                phase=f"tool_intent_{recovery_policy}", safety=recovery_policy,
                payload={
                    "effect_id": effect_id, "result_id": result_id,
                    "tool_name": tool_name, "tool_call_id": tool_call_id, "args_hash": args_hash,
                },
            )
            row = ToolEffectLedger(
                effect_id=effect_id, result_id=result_id, run_id=run_id,
                operation_seq=receipt.operation_seq, event_type="intent",
                tool_name=tool_name, tool_call_id=tool_call_id, args_hash=args_hash,
                redacted_args=dict(redacted), idempotency_key=key, recovery_policy=recovery_policy,
            )
            clock_now = self._clock()
            db.add(row)
            db.add(ToolEffectLease(
                effect_id=effect_id, run_id=run_id, run_owner=owner, claim_owner=claim_owner,
                lease_expires_at=clock_now + timedelta(seconds=max(1, lease_seconds)), updated_at=clock_now,
            ))
            run.updated_at = clock_now
            db.flush()
            # Read before the commit expires the row, or it would be selected again.
            intent = self._intent_from_row(row)
            db.commit()
            return types.IntentDecision("execute", intent)

    retries = _conflict_retries
    while True:
        try:
            decision = admit()
            return decision if decision is not None else existing(key)
        except errors.ToolEffectError:
            raise
        except (IntegrityError, OperationalError) as exc:
            if key is not None:
                with self._sessions() as db:
                    recorded = _has_idempotency_key(db, key)
                if recorded:
                    return existing(key)
            if retries > 0:
                retries -= 1
                continue
            raise errors.ToolIntentCommitError(str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            raise errors.ToolIntentCommitError(str(exc)) from exc
