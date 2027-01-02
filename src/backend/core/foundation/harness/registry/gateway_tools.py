"""How a component takes part in the cloud gateway's tool calls.

The gateway tool is generic. A component registers here which of its tools run on this host,
which keep a durable receipt, and which ship bytes instead of a JSON body: what is packaged, which
endpoint receives it and how the reply is rewritten. Another binary-capable capability registers a
channel; it does not add a branch to the transport.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from core.foundation.harness.registry.slots import CollectionState

# components: name -> ToolOperations. channels and localizers: source plugin -> tool name -> its
# factory or function. receivers: gateway endpoint -> UploadReceiver.
_state = CollectionState(components=dict, channels=dict, localizers=dict, receivers=dict)

# ── Local dispatch and durable receipts ─────────────────────────


class RemoteOperationConflict(ValueError):
    """The authenticated operation key is already bound to another request."""


@dataclass(frozen=True)
class ToolOperations:
    receipt_tools: frozenset[str]
    local_tools: frozenset[str]
    bind: Callable[..., str]
    lookup: Callable[..., Any]
    remember: Callable[..., Any]
    dispatch_local: Callable[..., Any]
    prepare_arguments: Callable[..., dict] | None = None


def register_tool_operations(component: str, operations: ToolOperations) -> None:
    _state.components[component] = operations


def receipt_operations(tool_name: str) -> ToolOperations | None:
    return next((ops for ops in _state.components.values() if tool_name in ops.receipt_tools), None)


def local_tool_allowed(component: str, tool_name: str) -> bool:
    operations = _state.components.get(component)
    return operations is not None and tool_name in operations.local_tools


async def local_tool_result(component, tool_name, arguments, headers, *, authorize=None):
    if not local_tool_allowed(component, tool_name):
        return None
    dispatch = _state.components[component].dispatch_local
    return await dispatch(component, tool_name, arguments, headers, authorize=authorize)


def prepare_tool_arguments(tool_name, arguments, user_id, chat_id):
    operations = receipt_operations(tool_name)
    if operations is None or operations.prepare_arguments is None:
        return arguments
    return operations.prepare_arguments(tool_name, arguments, user_id, chat_id)


# ── Uploads ─────────────────────────────────────────────────────


@dataclass(frozen=True)
class UploadChannel:
    """How one component's tool turns its arguments into an upload."""

    endpoint: str  # gateway sub-path used instead of "call"
    content_type: str
    # (arguments, headers) -> (body bytes, options JSON string)
    package: Callable[[dict[str, Any], dict[str, str]], Awaitable[tuple[bytes, str]]]


@dataclass(frozen=True)
class UploadReceiver:
    options_model: Any
    max_bytes: int
    publish: Callable[..., Any]


def register_upload_channel(source_plugin, tool_name, factory, *, receiver=None):
    _state.channels.setdefault(source_plugin, {})[tool_name] = factory
    if receiver is not None:
        _state.receivers[factory().endpoint] = receiver


def register_result_localizer(source_plugin, tool_name, localize):
    _state.localizers.setdefault(source_plugin, {})[tool_name] = localize


def upload_receiver(endpoint):
    receiver = _state.receivers.get(endpoint)
    if receiver is None:
        raise RuntimeError("gateway upload component is not registered")
    return receiver


def upload_channel(source_plugin: str, tool_name: str) -> UploadChannel | None:
    """The declared upload channel for this plugin's tool, if it has one."""
    factory = _state.channels.get(str(source_plugin or ""), {}).get(tool_name)
    return factory() if factory is not None else None


def endpoint_plugin(endpoint: str) -> str | None:
    """Which providing plugin a gateway upload endpoint belongs to."""
    for plugin, tools in _state.channels.items():
        if any(factory().endpoint == endpoint for factory in tools.values()):
            return plugin
    return None


def result_localizer(source_plugin: str, tool_name: str):
    """The function that rewrites this tool's reply for this host, if the component has one."""
    return _state.localizers.get(source_plugin, {}).get(tool_name)
