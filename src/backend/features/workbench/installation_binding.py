"""Exact workbench installation adapter over the existing two installation stores."""

from dataclasses import dataclass
from datetime import datetime

from core.capabilities.plugin_resources.installation import Installation, resolve
from fastapi import HTTPException

@dataclass(frozen=True)
class DeviceRecord:
    install_id: str
    slug: str
    created_at: datetime
    ui_contributions: dict
    represented_install_id: str | None = None

def device_records(db, user_id):
    from features.desktop.capabilities import device_catalog, plugins, store
    from features.desktop.capabilities.local_plugin_runtime import enabled_for
    from core.foundation.harness.registry.run_capabilities import has_run_capabilities
    if not has_run_capabilities():
        return []
    result = []
    for inst in device_catalog.installations("plugin", user_id=user_id):
        if not inst.ready or not enabled_for(inst, user_id) or inst.created_at is None:
            continue
        component = store.get("plugin", inst.profile_id, inst.key, inst.resolved_revision)
        if component is None:
            continue
        try:
            manifest = plugins.load_manifest(component)
        except (OSError, ValueError):
            continue
        from core.foundation.db.models import InstalledPlugin
        represented = inst.payload.get("db_install_id")
        row = db.get(InstalledPlugin, represented) if represented else None
        stamp = row.created_at if row is not None else inst.created_at
        result.append(
            DeviceRecord(
                inst.install_id, inst.key, stamp, manifest.get("ui_contributions") or {}, represented
            )
        )
    return result

@dataclass(frozen=True)
class ListedInstallation:
    """What a listing shows of an installation; launching resolves the package itself."""
    install_id: str
    revision: str
    slug: str
    ui: dict

def listed(db, user_id, records):
    """``{install_id: installation, or the HTTPException exact() answers it with}`` for ``records``.

    The records of one listing share one preference query, one package query and at most one
    resolution of the user's runtime capabilities. Package archives are not read: only
    whether they exist decides here, and :func:`exact` still verifies the bytes on use.
    """
    from core.foundation.harness.registry.run_capabilities import has_run_capabilities
    if not has_run_capabilities():
        return _listed_rows(db, user_id, records)
    from features.desktop.capabilities import device_catalog
    installations = device_catalog.installations("plugin", user_id=user_id)
    result = {}
    for record in records:
        try:
            result[record.install_id] = exact(
                db, record.slug, user_id, record.install_id, installations=installations
            )
        except HTTPException as error:
            result[record.install_id] = error
    return result

def _listed_rows(db, user_id, rows):
    from core.capabilities.plugins.packaging.sources import resolve_plugin_dir
    from core.foundation.db.models.plugin_resource import PluginResourcePackage
    from features.workbench.ui.workspace_enabled import enabled_ids
    enabled = enabled_ids(db, rows, user_id)
    enabled |= _component_enabled_ids(db, [row for row in rows if row.install_id not in enabled], user_id)
    revisions = {
        row.install_id: (row.import_report or {}).get("package_revision")
        for row in rows if row.install_id in enabled
    }
    wanted = {revision for revision in revisions.values() if revision}
    stored = {
        revision
        for (revision,) in db.query(PluginResourcePackage.revision).filter(
            PluginResourcePackage.revision.in_(wanted)
        )
    } if wanted else set()
    result = {}
    for row in rows:
        if row.install_id not in enabled:
            result[row.install_id] = HTTPException(403, "plugin_not_enabled")
            continue
        revision = revisions[row.install_id]
        if revision and revision not in stored:
            exact(db, row.slug, user_id, row.install_id)  # raises the resolver's own error
        if not revision and resolve_plugin_dir(row.slug) is None:
            result[row.install_id] = HTTPException(409, "plugin_package_missing")
            continue
        result[row.install_id] = ListedInstallation(
            row.install_id, revision or row.version or "", row.slug, row.ui_contributions
        )
    return result

def _component_enabled_ids(db, rows, user_id):
    """Rows enabled through one of their skills or connectors (same rule as the package resolver)."""
    from core.capabilities.plugins.packaging.sources import component_keys
    owned = {}
    for row in rows:
        components = row.component_ids or {}
        keys = set(component_keys(components, "skills")), set(component_keys(components, "mcp"))
        if any(keys):
            owned[row.install_id] = keys
    if not owned:
        return set()
    from core.capabilities.catalog.resolver import resolve_all_runtime_enabled
    skills, _, mcps = resolve_all_runtime_enabled(db, user_id)
    skills, mcps = set(skills or []), set(mcps or [])
    return {
        install_id for install_id, (own_skills, own_mcps) in owned.items()
        if own_skills & skills or own_mcps & mcps
    }

def exact(db, slug, user_id, install_id, *, installations=None):
    """``installations``: the user's device plugins when the caller has just listed them."""
    from features.desktop.capabilities import device_catalog, plugins, store
    from features.desktop.capabilities.dependency import component_hash
    from features.desktop.capabilities.local_plugin_runtime import enabled_for
    from core.foundation.harness.registry.run_capabilities import has_run_capabilities
    # Legacy resolver also accepts aliases. Workbench has no alias authority.
    if has_run_capabilities():
        candidates = [
            inst
            for inst in (
                device_catalog.installations("plugin", user_id=user_id)
                if installations is None else installations
            )
            if inst.install_id == install_id
        ]
        if candidates:
            inst = candidates[0]
            if inst.key != slug or not inst.ready or not enabled_for(inst, user_id):
                raise HTTPException(403, detail={"code": "installation_not_ready"})
            component = store.get("plugin", inst.profile_id, inst.key, inst.resolved_revision)
            expected_hash = inst.payload.get("resolved_content_hash") or inst.content_hash
            if component is None or component_hash(component) != expected_hash:
                raise HTTPException(409, detail={"code": "package_revision_invalid"})
            package = component.path / "package"
            if not package.is_dir():
                raise HTTPException(409, detail={"code": "package_asset_missing"})
            manifest = plugins.load_manifest(component)
            return Installation(
                inst.install_id, inst.resolved_revision, inst.key,
                manifest.get("ui_contributions") or {}, package,
            )
        if device_catalog.active():
            raise HTTPException(404, detail={"code": "app_not_found"})
    selected = resolve(db, slug, user_id, install_id)
    if selected.install_id != install_id or selected.slug != slug:
        raise HTTPException(404, detail={"code": "app_not_found"})
    return selected
