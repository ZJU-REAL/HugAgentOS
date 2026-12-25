"""Upgrade installed builtin Sites instructions without changing user connections."""

from __future__ import annotations

from core.infra.time import utc_now
from packaging.version import InvalidVersion, Version

_RETIRED_KV_TOOLS = {"site_kv_list", "site_kv_get", "site_kv_set", "site_kv_delete", "manage_legacy_site_data"}


def upgrade_builtin_sites(db) -> int:
    from core.capabilities.plugins.management import components as plugin_components, projection as plugin_projection
    from core.capabilities.plugins.packaging import sources as plugin_sources
    from core.capabilities.plugins.packaging.importer import normalize_plugin_dir
    from core.db.models import AdminMcpServer, AdminSkill, InstalledPlugin

    bundle = plugin_sources.resolve_plugin_dir("sites")
    if bundle is None:
        return 0
    normalized = normalize_plugin_dir(bundle)
    target, changed_owners = Version(normalized.version), []
    for install in db.query(InstalledPlugin).filter(InstalledPlugin.slug == "sites", InstalledPlugin.source == "builtin").all():
        try:
            if Version(install.version) >= target:
                continue
        except InvalidVersion:
            continue
        owner = install.owner_user_id
        ids = {k: list(v) for k, v in (install.component_ids or {}).items()}
        added_skills = []
        siblings = {sk.name: plugin_sources.make_skill_id("sites", sk.name, owner) for sk in normalized.skills}
        for sk in normalized.skills:
            sid = siblings[sk.name]
            row = db.get(AdminSkill, sid)
            if row is not None and (row.source_plugin != "sites" or row.owner_user_id != owner):
                continue
            if sid not in ids.get("skills", []):
                if row is not None:
                    continue
                added_skills.append(sid)
                ids.setdefault("skills", []).append(sid)
            elif row is None:
                continue
            existing = [db.get(AdminSkill, k) for k in ids.get("skills", []) if k != sid]
            enabled = row.is_enabled if row else any(it and it.is_enabled for it in existing)
            plugin_components.apply_skill(
                db, sk, slug="sites", owner_user_id=owner, secrets={}, required_secrets=[],
                enabled=enabled, validate_ontology_build=False, sibling_ids=siblings,
            )
        for mc in normalized.mcp:
            sid = plugin_sources.make_server_id("sites", mc.name, owner)
            row = db.get(AdminMcpServer, sid)
            if sid not in ids.get("mcp", []) or row is None or row.source_plugin != "sites" or row.owner_user_id != owner:
                continue
            merged = plugin_components.merge_tool_metadata(row.tools_json, list(mc.tools or []))
            row.tools_json = [t for t in merged if t.get("name") not in _RETIRED_KV_TOOLS]
            row.updated_at = utc_now()
        install.component_ids, install.version, install.updated_at = ids, normalized.version, utc_now()
        _refresh_existing_projection(db, install, added_skills)
        changed_owners.append(owner)
    if changed_owners:
        db.commit()
        for owner in set(changed_owners):
            plugin_projection.refresh_after_change(owner)
    return len(changed_owners)


def _refresh_existing_projection(db, install, added_skills):
    from core.capabilities.manifest_protocol import entity_content_hash
    from core.harness.registry.run_capabilities import has_run_capabilities
    from features.desktop.capabilities import plugins, registry, store
    from features.desktop.capabilities.paths import revision_for_hash

    if not has_run_capabilities():
        return
    current = registry.get("plugin:local:sites", db=db)
    if not current or not current.ready or current.payload.get("db_install_id") != install.install_id:
        return
    component = store.get("plugin", "local", "sites", current.resolved_revision)
    if component is None:
        return
    definition = plugins.load_manifest(component)
    definition["version"] = install.version
    if added_skills:
        definition.setdefault("components", {}).setdefault("skills", []).extend(added_skills)
    files = plugins.plugin_manifest_files(definition)
    content_hash = entity_content_hash(files)
    revision = revision_for_hash(content_hash)
    if store.get("plugin", "local", "sites", revision) is None:
        store.write_from_files("plugin", "local", "sites", revision, files)
    registry.upsert(
        profile_id=current.profile_id, ref=current.ref, display_name=current.display_name,
        description=current.description, version=install.version, content_hash=content_hash,
        source=current.source, source_plugin=current.source_plugin, db=db,
    )
    if added_skills:
        edges = registry.components_of(current.install_id)
        edges.update(plugins.component_install_ids(current.profile_id, definition))
        registry.set_components(current.install_id, edges, db=db)
    registry.set_state(current.install_id, "ready", resolved_revision=revision, db=db)
