"""The state machine every side-effecting tool call goes through."""

from __future__ import annotations

import asyncio
import inspect
import uuid
from contextlib import suppress
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Optional

from core.foundation.harness import tool_call_context
from core.runs.lease import renewal_interval, renewing
from core.runs.tool_effects import errors, types
from core.runs.tool_effects.journal import ToolEffectJournal
from core.runs.tool_effects.registry import ToolRecoveryRegistry, call_adapter

Invoke = Callable[[], Awaitable[Any] | Any]


@dataclass(frozen=True)
class _Claim:
    """The intent this gateway may act on, and the owners that prove it."""

    intent: types.ToolIntent
    run_owner: str
    claim_owner: str
    lost: asyncio.Event

    def require_held(self) -> None:
        if self.lost.is_set():
            raise errors.ToolEffectLeaseLost(self.intent.effect_id)

    def outcome(self, result: Any, state: str, *, invoked: bool) -> types.ToolExecutionOutcome:
        return types.ToolExecutionOutcome(
            result, self.intent.effect_id, self.intent.result_id, state, invoked
        )


class ToolEffectGateway:
    """The single execution state machine used by production middleware and tests."""

    def __init__(
        self,
        journal: ToolEffectJournal,
        registry: ToolRecoveryRegistry,
        *,
        poll_interval: float = 0.05,
        lease_seconds: int = 300,
    ) -> None:
        self.journal = journal
        self.registry = registry
        self.poll_interval = poll_interval
        self.lease_seconds = lease_seconds

    async def execute_outcome(
        self,
        call: types.ToolCall,
        invoke: Invoke,
        *,
        classify_failure: Optional[Callable[[Any], bool]] = None,
    ) -> types.ToolExecutionOutcome:
        claim_owner = f"tool:{uuid.uuid4().hex}"
        policy = self.registry.resolve(call.tool_name)
        decision = await self._admit(call, claim_owner, policy.policy)
        intent = decision.intent
        if decision.action == "known":
            return types.ToolExecutionOutcome(
                decision.result, intent.effect_id, intent.result_id, decision.result_state, False
            )
        if decision.action == "unknown":
            raise errors.ToolOutcomeUnknown(intent.effect_id)
        if decision.action not in ("execute", "reconcile"):
            raise errors.ToolEffectError(f"unsupported tool intent action: {decision.action}")

        def renew() -> bool:
            return self.journal.renew_invocation_claim(
                intent.effect_id,
                run_owner=call.owner,
                claim_owner=claim_owner,
                lease_seconds=self.lease_seconds,
            )

        # ``begin_intent`` returns execute/reconcile only with this claim
        # already holding a fresh lease, validated under the owned-run lock.
        async with renewing(renew, renewal_interval(self.lease_seconds, floor=0.05)) as lost:
            claim = _Claim(intent, call.owner, claim_owner, lost)
            token = tool_call_context.CURRENT_TOOL_EFFECT.set(
                tool_call_context.ToolInvocationContext(
                    intent.effect_id,
                    intent.result_id,
                    intent.idempotency_key,
                    intent.run_id,
                    claim_owner,
                )
            )
            try:
                if decision.action == "reconcile":
                    settled = await self._reconcile(claim, policy)
                    if settled is not None:
                        return settled
                return await self._invoke(claim, invoke, classify_failure)
            except (asyncio.CancelledError, errors.ToolOutcomeUnknown):
                await self._abandon(claim)
                raise
            except Exception as exc:
                await self._abandon(claim)
                raise errors.ToolOutcomeUnknown(intent.effect_id) from exc
            finally:
                tool_call_context.CURRENT_TOOL_EFFECT.reset(token)

    async def _admit(
        self, call: types.ToolCall, claim_owner: str, recovery_policy: str
    ) -> types.IntentDecision:
        """Record the intent, waiting while another claim works on the same effect."""
        while True:
            decision = await asyncio.to_thread(
                self.journal.begin_intent,
                call,
                claim_owner=claim_owner,
                recovery_policy=recovery_policy,
                lease_seconds=self.lease_seconds,
            )
            if decision.action != "wait":
                return decision
            await asyncio.sleep(self.poll_interval)
            terminal = await asyncio.to_thread(self.journal.terminal_decision, decision.effect_id)
            if terminal is not None:
                return terminal

    async def _reconcile(
        self, claim: _Claim, policy: types.ToolPolicy
    ) -> Optional[types.ToolExecutionOutcome]:
        """The effect's settled outcome, or None when it provably was not applied yet."""
        if policy.reconciler is None:
            await self._fail_unknown(claim, "reconcile policy has no reconciliation adapter")
        found = types.ReconciliationResult.of(await call_adapter(policy.reconciler, claim.intent))
        claim.require_held()
        if found.outcome == "applied":
            result = await self._commit(claim, found.result, reconciled=True)
            return claim.outcome(result, "success", invoked=False)
        if found.outcome != "not_applied":
            await self._fail_unknown(claim, "reconciliation could not determine external outcome")
        return None

    async def _invoke(
        self, claim: _Claim, invoke: Invoke, classify_failure: Optional[Callable[[Any], bool]]
    ) -> types.ToolExecutionOutcome:
        value = invoke()
        result = await value if inspect.isawaitable(value) else value
        claim.require_held()
        failed = classify_failure is not None and bool(classify_failure(result))
        # A returned error payload is still a definitive tool outcome.
        # Persist it and give the original error back to the model so
        # it can correct the request or explain an authorization issue.
        # ToolOutcomeUnknown is reserved for invocations that never
        # produced a result at all (exceptions, disconnects, crashes).
        result = await self._commit(claim, result, failed=failed)
        return claim.outcome(result, "error" if failed else "success", invoked=True)

    async def _commit(self, claim: _Claim, result: Any, **how: bool) -> Any:
        return await asyncio.to_thread(
            self.journal.commit_result,
            claim.intent.effect_id,
            run_owner=claim.run_owner,
            claim_owner=claim.claim_owner,
            result=result,
            **how,
        )

    async def _fail_unknown(self, claim: _Claim, reason: str) -> None:
        await asyncio.to_thread(
            self.journal.mark_unknown,
            claim.intent.effect_id,
            owner=claim.run_owner,
            claim_owner=claim.claim_owner,
            reason=reason,
        )
        raise errors.ToolOutcomeUnknown(claim.intent.effect_id)

    async def _abandon(self, claim: _Claim) -> None:
        with suppress(Exception):
            await asyncio.to_thread(
                self.journal.abandon_invocation_claim,
                claim.intent.effect_id,
                run_owner=claim.run_owner,
                claim_owner=claim.claim_owner,
            )
