"""Which tool call the current task is inside: shared by nested calls, transports and run entry points."""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
from typing import Optional

CURRENT_TOOL_CALL_ID: ContextVar[str] = ContextVar("jx_current_tool_call_id", default="")
CURRENT_RUN_BINDING: ContextVar[tuple[str, str] | None] = ContextVar(
    "jx_current_run_binding", default=None
)


@dataclass(frozen=True)
class ToolInvocationContext:
    """The ledger entry of the call being executed, for adapters that must repeat it safely."""

    effect_id: str
    result_id: str
    idempotency_key: str
    run_id: str
    fencing_owner: str


CURRENT_TOOL_EFFECT: ContextVar[Optional[ToolInvocationContext]] = ContextVar(
    "jx_current_tool_effect", default=None
)
