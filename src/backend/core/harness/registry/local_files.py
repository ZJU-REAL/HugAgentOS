"""Host-owned file grants and recovery snapshots used by core operations."""
from __future__ import annotations
from core.harness.registry._slot import BundleSlot

_slot = BundleSlot("security", "snapshots")
local_file_services = _slot.accessor()


def register_local_file_services(security, snapshots) -> None:
    _slot.set_fields(security=security, snapshots=snapshots)


grants_for_gate = _slot.forward_method("security", "grants_for_gate", "Local file security provider is not registered")
policy_for_gate = _slot.forward_method("security", "policy_for_gate", "Local file security provider is not registered")
snapshot = _slot.forward_method("snapshots", "snapshot", "Local file snapshot provider is not registered")
security_for_gate = _slot.forward_method(
    "security", "security_for_gate", "Local file security provider is not registered"
)


def maybe_snapshot_local(real_path: str) -> str | None:
    from core.config.local_mode import local_mode_enabled

    if not local_mode_enabled():
        return None
    return _slot.require("snapshots", "Local file snapshot provider is not registered").maybe_snapshot_local(real_path)
