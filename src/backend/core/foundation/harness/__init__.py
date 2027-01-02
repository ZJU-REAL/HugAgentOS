"""Framework-neutral harness contracts.

Nothing in this package imports an agent framework. Framework adapters live in
``core.agent`` and translate their native objects into these stable contracts.
"""

from core.foundation.harness.events import Event, EventSink
from core.foundation.harness.hooks import (
    Decision,
    DecisionKind,
    FailureMode,
    HookBus,
    HookContractError,
    HookPaused,
    HookRejected,
    HookSpec,
    HookStage,
    Invocation,
    find_hook_paused,
)
from core.foundation.harness.usage import AttemptUsage, MemoryUsageRecorder, UsageAttempt

__all__ = [
    "AttemptUsage",
    "Decision",
    "DecisionKind",
    "Event",
    "EventSink",
    "FailureMode",
    "HookBus",
    "HookContractError",
    "HookPaused",
    "HookRejected",
    "HookSpec",
    "HookStage",
    "Invocation",
    "MemoryUsageRecorder",
    "UsageAttempt",
    "find_hook_paused",
]
