"""Host-selected run capability preparation; cloud hosts run without device code."""
from __future__ import annotations
from typing import Any, Protocol
from core.foundation.harness.registry.slots import CollectionState


class PreparedCapabilities(Protocol):
    def prompt_section(self) -> str: ...
    def tool_guard(self, *, scope_id: str): ...
    def bind_mcp(self, servers: dict, resolution: Any) -> dict: ...
    def preflight(self, **context: Any) -> PreparedCapabilities: ...


class CloudCapabilities:
    def cloud_plugin_selection(self, plugin_id, user_id): return None
    def resolve_explicit_ids(self, user_id, skill_ids, mcp_ids, explicit_skill_ids=()): return skill_ids, mcp_ids
    def plugin_skill_defaults(self, user_id, skill_ids): return skill_ids
    def ensure_ready(self, user_id, *, skill_keys=None, plugin_keys=None): return None
    def available_skill_names(self, names, *, user_id): return list(names)
    def plugin_binding_ids(self, plugin_ids, *, user_id): return [], []
    async def prepare(self, request, scope, selection): return None


_default = CloudCapabilities()
_state = CollectionState(providers=dict)


def register_run_capability_provider(name, provider, *, enabled):
    _state.providers[name] = (enabled, provider)


def run_capability_provider():
    for enabled, provider in tuple(_state.providers.values()):
        if enabled():
            return provider
    return _default


def has_run_capabilities() -> bool:
    return run_capability_provider() is not _default


async def prepare_run_capabilities(request, scope, selection):
    """What the host freezes for this run (``DeviceCapabilities``), or None when it freezes nothing.

    ``scope`` and ``selection`` are the assembly's (``core.agent.assembly``); the provider only
    reads them.
    """
    return await run_capability_provider().prepare(request, scope, selection)


def ensure_cloud_ready(user_id, *, skill_keys=None, plugin_keys=None):
    return run_capability_provider().ensure_ready(user_id, skill_keys=skill_keys, plugin_keys=plugin_keys)


def filter_available_names(names, *, user_id):
    return run_capability_provider().available_skill_names(names, user_id=user_id)


def cloud_binding_ids(plugin_ids, *, user_id=None):
    return run_capability_provider().plugin_binding_ids(plugin_ids, user_id=user_id)


def plugin_skill_defaults(user_id, skill_ids):
    return run_capability_provider().plugin_skill_defaults(user_id, skill_ids)


def resolve_explicit_ids(user_id, skill_ids, mcp_ids, explicit_skill_ids=()):
    return run_capability_provider().resolve_explicit_ids(user_id, skill_ids, mcp_ids, explicit_skill_ids)


def cloud_plugin_selection(plugin_id, user_id):
    return run_capability_provider().cloud_plugin_selection(plugin_id, user_id)
