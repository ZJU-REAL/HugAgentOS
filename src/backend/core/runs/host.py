"""Run services installed by the application composition root."""

from __future__ import annotations

from core.agent.ports import register_tool_effect_runtime
from core.foundation.db.engine import SessionLocal
from core.foundation.harness import run_overrides
from core.foundation.harness.hooks import Decision, HookSpec, HookStage
from core.foundation.harness.registry.core_services import register_run_cancellation
from core.foundation.harness.registry.extension_points import register_hook_factory
from core.runs import control
from core.runs.journal.run_journal import RunJournal
from core.runs.tool_effects.errors import ToolEffectError, ToolIntentCommitError
from core.runs.tool_effects.gateway import ToolEffectGateway
from core.runs.tool_effects.journal import ToolEffectJournal
from core.runs.tool_effects.registry import DEFAULT_TOOL_RECOVERY_REGISTRY
from core.runs.tool_effects.types import ToolCall, ToolExecutionOutcome


class DurableToolEffects:
    """Durable tool execution as the model runtime asks for it."""

    def __init__(self, session_factory=None, registry=None):
        self.gateway = ToolEffectGateway(
            ToolEffectJournal(session_factory or SessionLocal),
            registry or DEFAULT_TOOL_RECOVERY_REGISTRY,
        )

    async def execute_outcome(
        self, *, invoke, classify_failure=None, **call
    ) -> ToolExecutionOutcome:
        return await self.gateway.execute_outcome(
            ToolCall(**call), invoke, classify_failure=classify_failure
        )

    def interruptible(self, tool_name):
        """A user steer may cancel this tool mid-call. Reconcile-policy tools
        write remote state whose outcome must stay knowable, so they finish."""
        return self.gateway.registry.resolve(tool_name).policy != "reconcile"

    def binding_error(self, message):
        return ToolIntentCommitError(message)

    def response_error(self, message):
        return ToolEffectError(message)


def _require_durable_binding(invocation):
    identity = invocation.data.get("identity", {})
    if not invocation.run_id or not identity.get("journal_owner") or not invocation.operation_name:
        return Decision.reject("tool execution requires a durable run_id and journal_owner binding")
    return Decision()


def _tool_effect_hooks(request):
    if not run_overrides.durable_tools():
        # A shadow run keeps no ledger; its own tool policy decides what may execute.
        return
    yield HookSpec(
        "durable_tool_binding", HookStage.BEFORE_TOOL, _require_durable_binding, priority=800
    )


async def _cancel_run(run_id: str, *, user_id: str, stop_terminal_worker: bool = False) -> bool:
    return await control.cancel_run(
        run_id, user_id=user_id, stop_terminal_worker=stop_terminal_worker
    )


def register() -> None:
    register_hook_factory(_tool_effect_hooks)
    register_tool_effect_runtime(DurableToolEffects)
    register_run_cancellation(_cancel_run, cancel_in_session=RunJournal.cancel_in_session)
