"""Plugin packages: where they come from, how they are shown and enabled, and the marketplace."""

from __future__ import annotations

from core.foundation.harness.registry.slots import BundleSlot, CollectionState, SingleSlot

# ── Sources and upgrades ────────────────────────────────────────

_sources = CollectionState(sources=dict, upgrade_policy=lambda: None)
package_source_state = _sources.accessor()


def register_package_source(name: str, source) -> None:
    _sources.sources[name] = source


def package_source(name: str):
    return _sources.sources[name]


def register_package_upgrade_policy(policy) -> None:
    _sources.upgrade_policy = policy


def package_upgrade_policy():
    if _sources.upgrade_policy is None:
        raise RuntimeError(
            "Host must register the package upgrade policy before installing plugins"
        )
    return _sources.upgrade_policy


# ── Interface validation, presentation and enablement ───────────

_view = BundleSlot("project", "normalize", "find", "enabled", "workspace_only", "set_enabled")


def register_package_view(
    project, *, normalize, find, enabled, workspace_only, set_enabled
) -> None:
    _view.set_fields(
        project=project,
        normalize=normalize,
        find=find,
        enabled=enabled,
        workspace_only=workspace_only,
        set_enabled=set_enabled,
    )


public_package_view = _view.call_field("project", default_factory=dict)
normalize_ui = _view.call_field("normalize", "Package interface validator is not registered")
find_module = _view.call_field("find", "Package interface resolver is not registered")
enabled = _view.call_field("enabled", bool_result=True)
workspace_only = _view.call_field("workspace_only", bool_result=True)
set_enabled = _view.call_field("set_enabled", "Package enablement service is not registered")

# ── Marketplace listings, grants and installation operations ────

_marketplace = SingleSlot("provider", error="Host must register the marketplace catalog")
register_marketplace_catalog = _marketplace.register
marketplace_catalog = _marketplace.require
