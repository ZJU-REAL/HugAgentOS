"""Services this package needs from the ones above it (``core.runs``, ``core.jobs``).

``core.chat.host`` and ``core.runs`` register them at startup.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Protocol


class ToolEffectOutcome(Protocol):
    result: Any
    effect_id: str
    result_id: str
    result_state: str
    invoked: bool


class ToolEffectRuntime(Protocol):
    async def execute_outcome(self, **kwargs: Any) -> ToolEffectOutcome: ...
    def interruptible(self, tool_name: str) -> bool: ...
    def binding_error(self, message: str) -> Exception: ...
    def response_error(self, message: str) -> Exception: ...


@dataclass
class PortsState:
    tool_effect_factory: Callable[..., ToolEffectRuntime] | None = None
    parent_snapshot: Callable[..., dict] | None = None


_STATE = PortsState()


def process_state() -> PortsState:
    return _STATE


def register_parent_snapshot(factory: Callable[..., dict]) -> None:
    process_state().parent_snapshot = factory


def snapshot_parent_runtime(request: Any, **kwargs: Any) -> dict:
    if process_state().parent_snapshot is None:
        raise RuntimeError("Parent runtime snapshot service is not registered")
    return process_state().parent_snapshot(request, **kwargs)


def register_tool_effect_runtime(factory: Callable[..., ToolEffectRuntime]) -> None:
    process_state().tool_effect_factory = factory


def tool_effect_runtime(session_factory=None, registry=None) -> ToolEffectRuntime:
    if process_state().tool_effect_factory is None:
        raise RuntimeError("Tool effect execution service is not registered")
    return process_state().tool_effect_factory(session_factory, registry)
