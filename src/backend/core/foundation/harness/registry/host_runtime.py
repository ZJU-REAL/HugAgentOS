"""The machine this backend runs on: which work goes to a remote plane, and local files and capabilities."""

from __future__ import annotations

from collections.abc import Callable

from core.foundation.config import local_mode
from core.foundation.harness.registry.slots import BundleSlot, SingleSlot

_remote_execution_required: Callable[[], bool] = lambda: False


def register_remote_execution_policy(predicate: Callable[[], bool]) -> None:
    global _remote_execution_required
    _remote_execution_required = predicate


def requires_remote_execution() -> bool:
    return bool(_remote_execution_required())


# ── File grants and recovery snapshots ──────────────────────────

_NO_SECURITY = "Local file security provider is not registered"
_NO_SNAPSHOTS = "Local file snapshot provider is not registered"
_files = BundleSlot("security", "snapshots")


def register_local_file_services(security, snapshots) -> None:
    _files.set_fields(security=security, snapshots=snapshots)


policy_for_gate = _files.forward_method("security", "policy_for_gate", _NO_SECURITY)
security_for_gate = _files.forward_method("security", "security_for_gate", _NO_SECURITY)
snapshot = _files.forward_method("snapshots", "snapshot", _NO_SNAPSHOTS)


def maybe_snapshot_local(real_path: str) -> str | None:
    if not local_mode.local_mode_enabled():
        return None
    return _files.require("snapshots", _NO_SNAPSHOTS).maybe_snapshot_local(real_path)


# ── Publication of local skill views and installation revisions ─

_publication = SingleSlot(
    "provider", error="Host must register local publication before changing local capabilities"
)
register_local_publication = _publication.register
local_publication = _publication.require
provision_plugin_assets = _publication.forward("provision_plugin_assets")
migrate_local_plugins = _publication.forward("migrate_local_plugins")
migrate_local_skills = _publication.forward("migrate_local_skills")
ensure_native_servers = _publication.forward("ensure_native_servers", is_async=True)
