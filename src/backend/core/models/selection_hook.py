"""Framework-neutral model choice before a run's context is assembled."""
from typing import Any, Mapping, Optional

from core.foundation.harness.hooks import Decision, FailureMode, HookSpec, HookStage, Invocation
from core.models.constants import EFFORT_KEYS

# The chat modes a run may name: the two that switch thinking off, then the effort levels.
_CHAT_MODES = frozenset(("turbo", "fast", *EFFORT_KEYS))


def chat_mode(value: Any, *, enable_thinking: bool = True) -> str:
    """The chat mode a run uses; a missing or unknown one follows the thinking switch.

    The documented contract of a chat request without ``chat_mode`` (thinking on →
    medium, off → fast), shared by agent assembly and the BEFORE_RUN hook.
    """
    mode = str(value or "").lower()
    if mode in _CHAT_MODES:
        return mode
    return "medium" if enable_thinking else "fast"


def resolve_selection(runtime: Mapping[str, Any]) -> Optional[dict]:
    """The model an unpinned run uses, or None when the run pinned its own.

    The one normalisation of (pinned, provider, chat mode): agent assembly and the
    BEFORE_RUN hook both resolve through it, so they always name the same model.
    """
    if runtime.get("model_pinned"):
        return None
    return {
        "provider_id": str(runtime.get("model_provider_id") or ""),
        "mode": chat_mode(
            runtime.get("chat_mode"), enable_thinking=runtime.get("enable_thinking", True)
        ),
    }


def select_model(invocation: Invocation) -> Decision:
    selection = resolve_selection(invocation.data.get("runtime", {}))
    if selection is None:
        return Decision()
    return Decision.modify({"model_selection": selection})


def model_selection_hook() -> HookSpec:
    return HookSpec("model_selection", HookStage.BEFORE_RUN, select_model,
                    priority=10, failure_mode=FailureMode.OPEN,
                    mutable_fields=frozenset({"model_selection"}))
