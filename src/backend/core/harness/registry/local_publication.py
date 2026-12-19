"""Host-owned publication of local skill views and installation revisions."""
from __future__ import annotations
from core.harness.registry._slot import SingleSlot

_slot = SingleSlot(
    "provider",
    error="Host must register local publication before changing local capabilities",
)
registration_state = _slot.accessor()
register_local_publication = _slot.register
local_publication = _slot.require
provision_plugin_assets = _slot.forward("provision_plugin_assets")
migrate_local_plugins = _slot.forward("migrate_local_plugins")
migrate_local_skills = _slot.forward("migrate_local_skills")
ensure_native_servers = _slot.forward("ensure_native_servers", is_async=True)
