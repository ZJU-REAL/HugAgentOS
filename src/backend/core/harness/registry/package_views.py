"""Host-owned package interface validation, presentation and enablement."""
from core.harness.registry._slot import BundleSlot

_slot = BundleSlot("project", "normalize", "find", "enabled", "workspace_only", "set_enabled")
package_views = _slot.accessor()


def register_package_view(project, *, normalize, find, enabled, workspace_only, set_enabled) -> None:
    _slot.set_fields(
        project=project, normalize=normalize, find=find, enabled=enabled, workspace_only=workspace_only, set_enabled=set_enabled
    )


public_package_view = _slot.call_field("project", default_factory=dict)
normalize_ui = _slot.call_field("normalize", "Package interface validator is not registered")
find_module = _slot.call_field("find", "Package interface resolver is not registered")
enabled = _slot.call_field("enabled", bool_result=True)
workspace_only = _slot.call_field("workspace_only", bool_result=True)
set_enabled = _slot.call_field("set_enabled", "Package enablement service is not registered")
