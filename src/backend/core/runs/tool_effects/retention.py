"""Prune settled tool effect records and close orphaned intents."""

from __future__ import annotations

from datetime import timedelta
from typing import Optional

from core.foundation.db.models import (
    ChatRun,
    ChatRunOperation,
    HarnessEventLog,
    HarnessUsageAttempt,
    ToolEffectLease,
    ToolEffectLedger,
)
from core.foundation.infra.time import as_utc
from core.runs.constants import LIVE_STATUSES
from core.runs.tool_effects import types
from core.runs.tool_effects.ledger import (
    EffectLedger,
    intent_from_row,
    intent_query,
    locked_lease,
    terminal_row,
)
from sqlalchemy import and_, case, null

ATTENTION_RETENTION_FACTOR = 4


class Retention(EffectLedger):
    def prune_settled(self, *, retention_days: int = 7) -> int:
        """Drop per-run recovery/observability facts of long-terminal runs.

        Covers the tool effect ledger and leases plus the other append-only
        per-run journals (harness usage attempts, harness events, run
        operations); without this they grow without bound.

        The run's ``recovery_snapshot`` goes the same way: it carries the whole
        conversation as of that turn, so a long chat stores roughly its own history
        once per turn. Only crash recovery reads it, and only for live runs, which
        the filters below exclude. ``request_payload`` stays: where the run came
        from, its kind and the question asked are read long after it ended. The
        run's ``updated_at`` stays too, because a cleanup is not activity.

        ``needs_attention`` is kept ``ATTENTION_RETENTION_FACTOR`` times longer
        rather than exempted, in every tier above: nothing in the backend moves a
        run out of that status, so an exemption would pin its records for good.
        """
        now = as_utc(self._clock())
        cutoff = now - timedelta(days=retention_days)
        attention_cutoff = now - timedelta(days=retention_days * ATTENTION_RETENTION_FACTOR)
        earliest_cutoff = max(cutoff, attention_cutoff)
        tier = case((ChatRun.status == "needs_attention", attention_cutoff), else_=cutoff)
        with self.sessions() as db:

            def _prunable(run_col, stamp):
                """Row whose run is terminal and past that run's retention tier.

                ``stamp < earliest_cutoff`` is implied by the EXISTS (it is the
                loosest of the tiers) and stated anyway: it is the only
                predicate on these tables an index can serve, and without it the
                planner has nothing to range-scan on.
                """
                return and_(
                    stamp < earliest_cutoff,
                    db.query(ChatRun.run_id)
                    .filter(
                        ChatRun.run_id == run_col,
                        ChatRun.status.notin_(LIVE_STATUSES),
                        stamp < tier,
                    )
                    .exists(),
                )

            deleted = (
                db.query(ToolEffectLedger)
                .filter(_prunable(ToolEffectLedger.run_id, ToolEffectLedger.created_at))
                .delete(synchronize_session=False)
            )
            db.query(ToolEffectLease).filter(
                _prunable(ToolEffectLease.run_id, ToolEffectLease.updated_at)
            ).delete(synchronize_session=False)
            for model in (HarnessUsageAttempt, HarnessEventLog, ChatRunOperation):
                deleted += (
                    db.query(model)
                    .filter(_prunable(model.run_id, model.created_at))
                    .delete(synchronize_session=False)
                )
            deleted += (
                db.query(ChatRun)
                .filter(
                    ChatRun.status.notin_(LIVE_STATUSES),
                    ChatRun.completed_at < earliest_cutoff,
                    ChatRun.completed_at < tier,
                    ChatRun.recovery_snapshot.isnot(None),
                )
                .update(
                    {ChatRun.recovery_snapshot: null(), ChatRun.updated_at: ChatRun.updated_at},
                    synchronize_session=False,
                )
            )
            db.commit()
            return deleted


    def settle_terminal_run_intent(self, effect_id: str) -> Optional[types.ToolIntent]:
        """Close an orphan intent without replay after its owning run is terminal.

        Cancellation/failure is a hard replay boundary: the user's stopped run
        must never perform a delayed external action.  We still append an
        ``unknown_outcome`` fact so the intent cannot remain pending forever.
        """
        with self.sessions() as db:
            intent = intent_query(db, effect_id).with_for_update().one_or_none()
            if intent is None or terminal_row(db, effect_id) is not None:
                return None
            # Lease before run, like every other path that takes both.
            lease = locked_lease(db, effect_id)
            run = (
                db.query(ChatRun)
                .filter(ChatRun.run_id == intent.run_id)
                .with_for_update()
                .one_or_none()
            )
            if run is None or run.status in (*LIVE_STATUSES, "needs_attention"):
                return None
            terminal_status = str(run.status)
            unknown = types.EffectEvent(
                "unknown_outcome",
                "tool_outcome_unknown_after_terminal_run",
                phase=str(run.run_phase or terminal_status),
                safety="manual_review",
                error=f"run became {terminal_status} before the tool outcome committed",
                terminal=True,
            )
            self.append_event(db, run, intent, unknown, owner="system:terminal-settlement")
            # append_event advances only the operation ledger. Preserve the
            # authoritative terminal verdict and merely close the effect claim.
            run.status = terminal_status
            lease.claim_owner = None
            lease.lease_expires_at = None
            lease.updated_at = self._clock()
            run.updated_at = self._clock()
            db.commit()
            return intent_from_row(intent)
