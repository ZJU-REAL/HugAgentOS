"""MCP work done by the host: tool discovery, capability management, and calls answered here.

An MCP server runs in its own process, without the run's sandbox. A feature that owns a
server claims the calls carrying one argument, and serves them where the sandbox is.
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable, Mapping, Optional

from core.foundation.harness.registry.slots import CollectionState, SingleSlot

_client = SingleSlot("create", error="MCP client factory is not registered")
register_mcp_client_factory = _client.register
discover_tools = _client.call_fn()

_manager = SingleSlot("execute", error="Local capability manager is not registered")
register_manager_executor = _manager.register
execute_manager = _manager.call_fn()

# (tool name, arguments, server headers, the run: its ``request`` and ``agent``) -> the tool's result
BackendCall = Callable[[str, dict, Mapping[str, str], Any], Awaitable[dict]]

_backend = CollectionState(calls=dict)
backend_call_state = _backend.accessor()


class BackendCallError(RuntimeError):
    """A refusal or failure whose text is shown to the model."""


def register_backend_call(audience: str, argument: str, handler: BackendCall) -> None:
    """``audience`` is the built-in server (``core.capabilities.mcp.invocation.audience_for``)."""
    _backend.calls[argument] = (audience, handler)


def runs_in_backend(arguments: dict) -> bool:
    """Whether some feature would answer a call with these arguments, using the run's sandbox."""
    return any(arguments.get(argument) for argument in _backend.calls)


def backend_call(arguments: dict, url: Any) -> Optional[BackendCall]:
    for argument, (audience, handler) in _backend.calls.items():
        if arguments.get(argument):
            from core.capabilities.mcp.invocation import audience_for

            if audience_for(url) == audience:
                return handler
    return None
