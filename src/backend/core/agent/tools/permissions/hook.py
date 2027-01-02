"""Neutral authorization policy with an execution-scoped permission ticket."""
import json
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from core.foundation.harness.events import thaw_value
from core.foundation.harness.hooks import Decision, DecisionKind, HookSpec, HookStage
from core.workspace.sandbox.permissions.tickets import CURRENT_PERMISSION_TICKET, PermissionEnforcementError, call_args
from core.foundation.db.threads import run_db
from core.workspace.sandbox.permissions.revision import RunAuthorization
from .service import ToolPermissionService


@dataclass(frozen=True)
class PermissionCall:
    id: str
    name: str
    input: Any


class ToolPermissionHook:
    def __init__(self, service):
        self.service = service
        self.pending = {}
        # Stored authorization facts of this run, reused until a grant write
        # moves their revision.
        self.authorization = RunAuthorization()

    async def __call__(self, invocation):
        call = PermissionCall(str(invocation.metadata.get("tool_call_id") or
                                  invocation.data.get("metadata", {}).get("tool_call_id") or ""),
                              invocation.operation_name, thaw_value(invocation.data.get("tool_args", {})))
        # One worker-thread step reads everything this call is decided on: the
        # account preset and project scope (reused while no grant write moved
        # their revision) and the tool's resolved intents. Decisions stay here.
        runtime = self.service.runtime
        facts = None
        if self.authorization.needs_facts(runtime):
            spec = self.service.registry.get(call.name)
            facts = await run_db(self.authorization.prepare, runtime, spec, call_args(call))
            try:
                runtime = facts.checked_runtime()
            except PermissionEnforcementError as exc:
                return self.block(call.id, {"error": str(exc), "blocked": True},
                                  {"decision": "deny", "reason": "policy_unavailable"})
        outcome = await ToolPermissionService(
            self.service.registry, runtime, authorization=self.authorization,
        ).authorize(call, facts=facts)
        if not outcome.proceed:
            return self.block(call.id, outcome.payload or {"error": "工具权限判定拒绝执行", "blocked": True}, outcome.audit)
        self.pending[call.id] = outcome
        return Decision()

    @staticmethod
    def block(call_id, payload, audit):
        response = {"id": call_id, "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, default=str)}],
                    "state": "success" if payload.get("ok") and not payload.get("error") else "error",
                    "metadata": {"permission": dict(audit)}}
        return Decision(DecisionKind.REJECT, patch={"tool_response": response}, reason="permission outcome")

    @contextmanager
    def bind(self, call_id):
        outcome = self.pending.pop(call_id, None)
        if outcome is None:
            yield None
            return
        ticket = outcome.ticket
        if ticket is None:
            yield dict(outcome.audit)
            return
        token = CURRENT_PERMISSION_TICKET.set(ticket)
        try:
            yield ticket.audit_dict()
        finally:
            ticket.lifetime.expire()
            CURRENT_PERMISSION_TICKET.reset(token)

    def discard(self, call_id):
        outcome = self.pending.pop(call_id, None)
        if outcome is not None and outcome.ticket is not None:
            outcome.ticket.lifetime.expire()

    def spec(self):
        return HookSpec("tool_permission", HookStage.BEFORE_TOOL, self, priority=600,
                        timeout_ms=None, mutable_fields=frozenset({"tool_response"}))
