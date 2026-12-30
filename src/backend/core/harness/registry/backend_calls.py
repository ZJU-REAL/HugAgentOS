"""MCP calls the backend answers itself.

An MCP server runs in its own process, without the run's sandbox. A feature that owns a
server claims the calls carrying one argument, and serves them where the sandbox is.
"""
from __future__ import annotations

from typing import Any, Awaitable, Callable, Mapping, Optional

from core.harness.registry._slot import CollectionState

# (tool name, arguments, server headers, the run: its ``request`` and ``agent``) -> the tool's result
BackendCall = Callable[[str, dict, Mapping[str, str], Any], Awaitable[dict]]

_state = CollectionState(calls=dict)
registration_state = _state.accessor()


class BackendCallError(RuntimeError):
    """A refusal or failure whose text is shown to the model."""


def register_backend_call(audience: str, argument: str, handler: BackendCall) -> None:
    """``audience`` is the built-in server (``core.llm.mcp.invocation.audience_for``)."""
    _state.calls[argument] = (audience, handler)


def runs_in_backend(arguments: dict) -> bool:
    """Whether some feature would answer a call with these arguments, using the run's sandbox."""
    return any(arguments.get(argument) for argument in _state.calls)


def backend_call(arguments: dict, url: Any) -> Optional[BackendCall]:
    for argument, (audience, handler) in _state.calls.items():
        if arguments.get(argument):
            from core.llm.mcp.invocation import audience_for

            if audience_for(url) == audience:
                return handler
    return None
