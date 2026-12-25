"""Host-owned execution catalog selection, optional on cloud-only hosts."""
from __future__ import annotations
from core.harness.registry._slot import SingleSlot

_slot = SingleSlot("provider")
registration_state = _slot.accessor()
register_execution_catalog = _slot.register
bridge_context = _slot.forward("bridge_context", default=None)
apply_to_enabled_mcp_ids = _slot.forward("apply_to_enabled_mcp_ids", passthrough_first=True)
apply_to_enabled_skill_ids = _slot.forward("apply_to_enabled_skill_ids", passthrough_first=True)
cloud_gateway_mcp_configs = _slot.forward("cloud_gateway_mcp_configs", default_factory=dict)
local_plugin_configs = _slot.forward("local_plugin_configs", default_factory=dict)


def authorizes_manager(user_id, server_id, manager):
    config = local_plugin_configs(user_id).get(server_id)
    return bool(config and config.get("gateway_plugin") == manager)
