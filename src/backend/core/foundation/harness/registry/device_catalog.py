"""What the execution device adds to the capability catalogs; empty on cloud-only hosts."""

from __future__ import annotations

from core.foundation.harness.registry.slots import SingleSlot

# ── Capabilities installed on the device ────────────────────────

_device = SingleSlot("provider", error="Device catalog is not registered")
register_device_catalog = _device.register
active = _device.forward("active", bool_result=True)
agent_entries = _device.forward("agent_entries", default_factory=list)
plugin_entries = _device.forward("plugin_entries", default_factory=list)
catalog_overlay = _device.forward("catalog_overlay", default_factory=dict)
installations = _device.forward("installations", default_factory=list)
resolve_plugin = _device.forward("resolve_plugin", default=None)
account_plugin_installations = _device.forward("account_plugin_installations", default_factory=list)
owned_identities = _device.forward("owned_identities", default_factory=set)


def merge_items(base, projected, *, key):
    if _device.get() is None and not projected:
        return base
    return _device.require().merge_items(base, projected, key=key)


# ── Which MCP servers and skills a run on this host uses ────────

_execution = SingleSlot("provider")
register_execution_catalog = _execution.register
bridge_context = _execution.forward("bridge_context", default=None)
apply_to_enabled_mcp_ids = _execution.forward("apply_to_enabled_mcp_ids", passthrough_first=True)
apply_to_enabled_skill_ids = _execution.forward(
    "apply_to_enabled_skill_ids", passthrough_first=True
)
cloud_gateway_mcp_configs = _execution.forward("cloud_gateway_mcp_configs", default_factory=dict)
local_plugin_configs = _execution.forward("local_plugin_configs", default_factory=dict)


def authorizes_manager(user_id, server_id, manager):
    config = local_plugin_configs(user_id).get(server_id)
    return bool(config and config.get("gateway_plugin") == manager)
