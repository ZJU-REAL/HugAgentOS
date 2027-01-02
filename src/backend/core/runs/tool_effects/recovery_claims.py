"""Claim and settle intents during recovery."""

from __future__ import annotations

from datetime import timedelta
from typing import Any, Optional

from core.foundation.auth.scoped_access.api_key_runs import authorize_run_execution
from core.foundation.db.models import ChatRun, ToolEffectLease, ToolEffectLedger
from core.runs.constants import LIVE_STATUSES
from core.runs.tool_effects import errors, types
from core.runs.tool_effects.ledger import (
    intent_from_row,
    intent_query,
    locked_lease,
    recovery_claimed,
    terminal_row,
)
from core.runs.tool_effects.result_transactions import ResultTransactions
from sqlalchemy import or_

# How long a failed adapter waits before recovery may claim the effect again.
_RETRY_SECONDS = 30

# Failed claims after which the outcome counts as unknown; the chat stays busy until then.
_MAX_ATTEMPTS = 10


class RecoveryClaims(ResultTransactions):
    def claim_recovery_intent(
        self,
        effect_id: str,
        *,
        recovery_owner: str,
        lease_seconds: int = 120,
    ) -> Optional[types.ToolIntent]:
        with self.sessions() as db:
            intent = intent_query(db, effect_id).one_or_none()
            if intent is None or terminal_row(db, effect_id) is not None:
                return None
            now = self._clock()
            if not authorize_run_execution(db, intent.run_id, now):
                return None
            # Lease before run, like every other path that takes both.
            locked_lease(db, effect_id)
            expires = now + timedelta(seconds=max(1, lease_seconds))
            run_affected = (
                db.query(ChatRun)
                .filter(
                    ChatRun.run_id == intent.run_id,
                    ChatRun.status.in_((*LIVE_STATUSES, "needs_attention")),
                    or_(
                        ChatRun.lease_owner.is_(None),
                        ChatRun.lease_expires_at.is_(None),
                        ChatRun.lease_expires_at <= now,
                        ChatRun.lease_owner == recovery_owner,
                    ),
                )
                .update(
                    {
                        ChatRun.status: "running",
                        ChatRun.lease_owner: recovery_owner,
                        ChatRun.lease_expires_at: expires,
                        ChatRun.updated_at: now,
                    },
                    synchronize_session=False,
                )
            )
            if not run_affected:
                db.rollback()
                return None
            lease_affected = (
                db.query(ToolEffectLease)
                .filter(
                    ToolEffectLease.effect_id == effect_id,
                    or_(
                        ToolEffectLease.lease_expires_at.is_(None),
                        ToolEffectLease.lease_expires_at <= now,
                        ToolEffectLease.claim_owner == recovery_owner,
                    ),
                )
                .update(
                    {
                        ToolEffectLease.run_owner: recovery_owner,
                        ToolEffectLease.claim_owner: recovery_owner,
                        ToolEffectLease.lease_expires_at: expires,
                        ToolEffectLease.updated_at: now,
                    },
                    synchronize_session=False,
                )
            )
            if not lease_affected or terminal_row(db, effect_id) is not None:
                db.rollback()
                return None
            db.expire_all()
            run = db.get(ChatRun, intent.run_id)
            self.append_event(db, run, intent, recovery_claimed(intent.recovery_policy), owner=recovery_owner)
            db.commit()
            return intent_from_row(intent)


    def commit_recovered_result(
        self,
        effect_id: str,
        result: Any,
        *,
        recovery_owner: str,
    ) -> Any:
        value = self.commit_result(
            effect_id,
            run_owner=recovery_owner,
            claim_owner=recovery_owner,
            result=result,
            reconciled=True,
        )
        with self.sessions() as db:
            lease = locked_lease(db, effect_id)
            run = db.query(ChatRun).filter(ChatRun.run_id == lease.run_id).with_for_update().one()
            if lease.run_owner != recovery_owner or run.lease_owner != recovery_owner:
                raise errors.ToolEffectLeaseLost(effect_id)
            run.lease_owner = None
            run.lease_expires_at = None
            run.updated_at = self._clock()
            db.commit()
        return value


    def release_recovery_claim(
        self,
        effect_id: str,
        *,
        recovery_owner: str,
    ) -> bool:
        """Defer a failed adapter without letting RunJournal resume past the pending effect.

        Returns False when the adapter has failed too often: the run then needs attention.
        """
        with self.sessions() as db:
            lease = locked_lease(db, effect_id)
            if lease.run_owner != recovery_owner or lease.claim_owner != recovery_owner:
                raise errors.ToolEffectLeaseLost(effect_id)
            run = db.query(ChatRun).filter(ChatRun.run_id == lease.run_id).with_for_update().one()
            if run.lease_owner != recovery_owner:
                raise errors.ToolEffectLeaseLost(effect_id)
            attempts = db.query(ToolEffectLedger.event_id).filter(
                ToolEffectLedger.effect_id == effect_id, ToolEffectLedger.event_type == "recovery_claim",
            ).count()
            if attempts >= _MAX_ATTEMPTS:
                self.mark_unknown_locked(
                    db, run, intent_query(db, effect_id).one(), lease,
                    owner=recovery_owner, claim_owner=recovery_owner,
                    reason=f"tool recovery failed {attempts} times",
                )
                run.writer_slot = None
                db.commit()
                return False
            retry_at = self._clock() + timedelta(seconds=_RETRY_SECONDS)
            lease.claim_owner = None
            lease.lease_expires_at = retry_at
            lease.updated_at = self._clock()
            run.lease_expires_at = retry_at
            run.updated_at = self._clock()
            db.commit()
            return True
