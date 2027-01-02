"""Recover tool effects left incomplete by a lost process."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from contextlib import suppress
from dataclasses import dataclass
from typing import Any, Optional

from core.foundation.harness.usage import (
    UsageAttempt,
    attempt_status_for_exception,
    record_usage_safely,
)
from core.foundation.observability.ledger import HarnessUsageLedger
from core.runs.constants import NEVER_REPLAY_REASON
from core.runs.lease import renewal_interval, renewing
from core.runs.tool_effects import errors, types
from core.runs.tool_effects.journal import ToolEffectJournal
from core.runs.tool_effects.registry import (
    DEFAULT_TOOL_RECOVERY_REGISTRY,
    ToolRecoveryRegistry,
    call_adapter,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Recovered:
    """What the adapters established: a result to commit, or why there is none."""

    action: str
    result: Any = None
    unknown_reason: Optional[str] = None


async def _recorded_call(usage_ledger: HarnessUsageLedger, handler, intent, phase: str) -> Any:
    started = time.monotonic()
    status = "failed"
    try:
        result = await call_adapter(handler, intent)
        status = "success"
        return result
    except asyncio.CancelledError:
        status = "cancelled"
        raise
    except Exception as exc:
        status = attempt_status_for_exception(exc)
        raise
    finally:
        try:
            await record_usage_safely(
                usage_ledger,
                UsageAttempt(
                    run_id=intent.run_id,
                    kind="tool",
                    operation_name=intent.tool_name,
                    effect_id=intent.effect_id,
                    status=status,
                    latency_ms=int((time.monotonic() - started) * 1_000),
                    metadata={"recovery_phase": phase},
                ),
            )
        except Exception:  # noqa: BLE001
            logger.debug("tool recovery usage persistence failed", exc_info=True)


async def _run_adapters(
    intent: types.ToolIntent,
    policy: types.ToolPolicy,
    usage_ledger: HarnessUsageLedger,
    claim_lost: asyncio.Event,
) -> _Recovered:
    if intent.recovery_policy == "never_replay":
        return _Recovered("needs_attention", unknown_reason=NEVER_REPLAY_REASON)
    if intent.recovery_policy == "replay_safe":
        if policy.replayer is None:
            raise errors.ToolEffectError("replay_safe policy has no replay adapter")
        result = await _recorded_call(usage_ledger, policy.replayer, intent, "replay")
        return _Recovered("replayed", result)
    if policy.reconciler is None:
        raise errors.ToolEffectError("reconcile policy has no reconciliation adapter")
    found = types.ReconciliationResult.of(
        await _recorded_call(usage_ledger, policy.reconciler, intent, "reconcile")
    )
    if claim_lost.is_set():
        raise errors.ToolEffectLeaseLost(intent.effect_id)
    if found.outcome == "applied":
        return _Recovered("reconciled", found.result)
    if found.outcome == "not_applied" and policy.replayer is not None:
        result = await _recorded_call(
            usage_ledger, policy.replayer, intent, "replay_after_reconcile"
        )
        return _Recovered("reconciled", result)
    return _Recovered(
        "needs_attention",
        unknown_reason="reconciliation could not determine external outcome",
    )


async def _recover_claimed(
    journal: ToolEffectJournal,
    intent: types.ToolIntent,
    policy: types.ToolPolicy,
    recovery_owner: str,
    claim_lost: asyncio.Event,
) -> str:
    """Settle one intent under this sweep's claim and return what was done."""
    effect_id = intent.effect_id
    try:
        recovered = await _run_adapters(
            intent, policy, HarnessUsageLedger(journal.sessions), claim_lost
        )
        if recovered.unknown_reason is not None:
            await asyncio.to_thread(
                journal.mark_unknown,
                effect_id,
                owner=recovery_owner,
                claim_owner=recovery_owner,
                reason=recovered.unknown_reason,
                release_writer=True,
            )
        else:
            if claim_lost.is_set():
                raise errors.ToolEffectLeaseLost(effect_id)
            await asyncio.to_thread(
                journal.commit_recovered_result,
                effect_id,
                recovered.result,
                recovery_owner=recovery_owner,
            )
        return recovered.action
    except Exception:  # noqa: BLE001 - release this claim and continue the sweep
        with suppress(errors.ToolEffectError):
            if not await asyncio.to_thread(
                journal.release_recovery_claim, effect_id, recovery_owner=recovery_owner
            ):
                return "needs_attention"
        return "retry"


async def recover_incomplete_tool_effects(
    *,
    journal: Optional[ToolEffectJournal] = None,
    registry: Optional[ToolRecoveryRegistry] = None,
    lease_seconds: int = 120,
    heartbeat_interval: Optional[float] = None,
) -> list[types.RecoverySweepDecision]:
    """Recover each orphan independently; one broken adapter cannot starve later work."""
    journal = journal or ToolEffectJournal()
    registry = registry or DEFAULT_TOOL_RECOVERY_REGISTRY
    interval = heartbeat_interval
    if interval is None:
        interval = renewal_interval(lease_seconds, floor=0.05)
    decisions: list[types.RecoverySweepDecision] = []
    for effect_id in await asyncio.to_thread(journal.pending_effect_ids):
        settled = await asyncio.to_thread(journal.settle_terminal_run_intent, effect_id)
        if settled is not None:
            decisions.append(
                types.RecoverySweepDecision(effect_id, settled.run_id, "terminal_unknown")
            )
            continue
        recovery_owner = f"tool-recovery:{uuid.uuid4().hex}"
        intent = await asyncio.to_thread(
            journal.claim_recovery_intent,
            effect_id,
            recovery_owner=recovery_owner,
            lease_seconds=lease_seconds,
        )
        if intent is None:
            continue

        # Bound now: the renewal runs in another task and must keep naming this effect.
        def renew(effect_id: str = effect_id, owner: str = recovery_owner) -> bool:
            return journal.renew_recovery_claim(
                effect_id, recovery_owner=owner, lease_seconds=lease_seconds
            )

        async with renewing(renew, interval) as claim_lost:
            action = await _recover_claimed(
                journal, intent, registry.resolve(intent.tool_name), recovery_owner, claim_lost
            )
        decisions.append(types.RecoverySweepDecision(effect_id, intent.run_id, action))
    return decisions
