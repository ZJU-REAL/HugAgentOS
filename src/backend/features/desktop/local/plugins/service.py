"""Device plugin lifecycle: immutable packages, transactional ownership and activation."""

import json
import tempfile
from pathlib import Path

from core.capabilities import archive as archive
from features.desktop.capabilities import registry
from features.desktop.capabilities import store
from core.capabilities.constants import LOCAL_PROFILE
from features.desktop.capabilities.paths import require_root, revision_for_hash
from features.desktop.capabilities.plugins import component_install_ids
from core.capabilities.reference import local_ref
from core.harness.registry.local_publication import local_publication
from features.desktop.local.skills import service as skill_service
from core.capabilities.plugins.management.package import serialized, snapshot


def _owned(user_id, install_id, db=None):
    inst = registry.get(install_id, db=db)
    if (
        not user_id
        or not inst
        or inst.kind != "plugin"
        or inst.profile_id != LOCAL_PROFILE
        or inst.state == "removed"
        or inst.payload.get("owner_user_id") != user_id
    ):
        raise PermissionError("plugin does not exist or is not owned by current user")
    return inst


def get(user_id, install_id):
    inst = _owned(user_id, install_id)
    comp = store.get("plugin", LOCAL_PROFILE, inst.key, inst.resolved_revision)
    return {
        "ok": True,
        "install_id": inst.install_id,
        "slug": inst.key,
        "name": inst.display_name,
        "revision": inst.resolved_revision,
        "source": "local",
        "version": inst.version,
        "description": inst.description,
        "enabled": inst.enabled,
        "path": str(comp.path) if comp else None,
        "components": inst.payload.get("components", {}),
        "import_report": inst.payload.get("import_report", {}),
    }


def list_plugins(user_id):
    if not user_id:
        raise PermissionError("authentication required")
    return [
        get(user_id, x.install_id)
        for x in registry.list_installations(kind="plugin", profile_id=LOCAL_PROFILE)
        if x.payload.get("owner_user_id") == user_id
    ]


def _prepare(user_id, root, key=None, *, skill_ids=None, server_ids=None):
    from features.desktop.capabilities.mcp_json import _validate_local_server
    from core.capabilities.plugins.packaging.importer import detect_manifest, normalize_plugin_dir
    from core.capabilities.manifest_protocol import entity_content_hash
    from core.capabilities.skills.installation import compute_install_id as compute_install_id

    np = normalize_plugin_dir(root)
    manifest = json.loads(detect_manifest(root)[1].read_text(encoding="utf-8"))
    executor = manifest.get("extensions", {}).get("org.hugagent", {}).get("local_execution")
    if executor:
        from core.capabilities.constants import EXECUTOR_CONTRACT_VERSION, EXECUTOR_MANAGERS

        if (
            executor.get("id") != np.slug
            or np.slug not in EXECUTOR_MANAGERS
            or executor.get("version") != EXECUTOR_CONTRACT_VERSION
        ):
            raise ValueError("unsupported plugin executor; upgrade required")
    key = key or compute_install_id(np.slug, user_id)
    children, servers = [], {}
    skill_ids = {
        child.name: (skill_ids or {}).get(child.name) or compute_install_id(child.name, key)
        for child in np.skills
    }
    server_ids = {
        mc.name: (server_ids or {}).get(mc.name) or compute_install_id(mc.name, key)
        for mc in np.mcp
    }
    for mcp in np.mcp:
        if mcp.headers:
            raise ValueError("package credentials must be configured outside plugin contents")
        sid = server_ids[mcp.name]
        raw = {
            "transport": mcp.transport,
            "command": mcp.command,
            "args": mcp.args,
            "url": mcp.url,
            "env": mcp.env_vars,
            "cwd": mcp.cwd,
            "enabled": mcp.name in np.default_enabled.get("mcp", []),
        }
        entry = _validate_local_server(sid, raw)
        # Keep paths relative to the retained package, never to the import staging directory.
        entry = json.loads(
            json.dumps(entry).replace("/workspace/plugins/" + mcp.name, "{plugin_root}")
        )
        servers[sid] = {
            **entry,
            "display_name": mcp.display_name,
            "description": mcp.description,
            "tools": mcp.tools,
        }
    components = {"skills": list(skill_ids.values()), "mcp": list(servers)}
    definition = {
        "slug": key,
        "package_slug": np.slug,
        "name": np.name,
        "version": np.version,
        "description": np.description,
        "category": np.category,
        "components": components,
        "component_identity_map": {"skills": skill_ids, "mcp": server_ids},
        "local_servers": servers,
        "manager_executor": executor,
        "connection": np.connection,
        "ui_contributions": np.ui,
        "import_report": {"dropped": np.dropped},
    }
    files = {"package/" + n: p.read_bytes() for n, p in archive.iter_files(root)}
    # entity_content_hash represents binary assets using the existing wire encoding.
    from core.capabilities.skills.binary_files import encode_upload

    files["plugin.json"] = json.dumps(definition, ensure_ascii=False, sort_keys=True)
    digest = entity_content_hash(
        {n: encode_upload(n, v) if isinstance(v, bytes) else v for n, v in files.items()}
    )
    existing = registry.get(registry.install_id("plugin", LOCAL_PROFILE, key))
    previous = (
        store.get("plugin", LOCAL_PROFILE, key, existing.resolved_revision)
        if existing and existing.state != "removed" and existing.resolved_revision
        else None
    )
    from features.desktop.capabilities.plugins import load_manifest
    old_ui = load_manifest(previous).get("ui_contributions") if previous else None
    candidate = bool(existing and existing.state != "removed" and (
        (np.ui or {}).get("version") == 3 or (old_ui or {}).get("version") == 3))
    if candidate:
        if existing.payload.get("owner_user_id") != user_id:
            raise PermissionError("plugin ownership conflict")
        from core.harness.registry.package_sources import package_upgrade_policy
        if revision_for_hash(digest) != existing.resolved_revision:
            package_upgrade_policy().reserve_local(existing, revision_for_hash(digest), files)
    comp = store.write_from_files("plugin", LOCAL_PROFILE, key, revision_for_hash(digest), files)
    if not candidate:
        children = _prepare_children(user_id, np, comp, skill_ids, server_ids)
    return np, key, definition, digest, comp, children



def _prepare_children(user_id, np, comp, skill_ids, server_ids):
    children = []
    from core.capabilities.skills.registry import load_skill_metadata_from_str
    for child in np.skills:
        load_skill_metadata_from_str(child.skill_content, child.name)
    with tempfile.TemporaryDirectory(prefix="plugin-skills-") as tmp:
        for child in np.skills:
            child_key = skill_ids[child.name]
            directory = Path(tmp) / child_key
            from core.harness.registry.local_publication import local_publication
            from core.capabilities.plugins.packaging.skill_transform import files as component_files

            archive.write_files(
                directory,
                component_files(
                    child,
                    skill_ids,
                    server_ids,
                    (local_publication().user_view_dir(user_id) or local_publication().device_view_dir()) / child_key,
                    comp.path / "package",
                ),
            )
            children.append(skill_service._prepare(user_id, directory, child_key))
    return children


def _component_conflict(existing, user_id, key, legacy_source):
    """Whether an existing skill row blocks this plugin from owning the component id.

    A removed row holds no live content (for example a hybrid DB projection pruned by
    ``skill_publication.prune_local``), so the plugin may take it over when it belongs
    to the same owner or is an unowned DB placeholder. Live rows and another user's
    removed rows keep the strict owner check. This applies to every publish, not only
    legacy migration: a user's own removed standalone skill may be taken over by a
    plugin that declares the same component id, as ``registry.upsert`` already revives
    removed rows.
    """
    if not existing:
        return False
    owner = existing.payload.get("owner_user_id")
    if existing.state == "removed" and (
        owner == user_id or (owner is None and existing.payload.get("from_db"))
    ):
        return False
    return existing.source_plugin not in (key, legacy_source) or owner != user_id


def _publish(user_id, prepared, db, *, legacy_source=None):
    np, key, definition, digest, comp, children = prepared
    # Validate every component owner before materializing any approved child.
    for child_key in definition["component_identity_map"]["skills"].values():
        previous_child = registry.get(registry.install_id("skill", LOCAL_PROFILE, child_key), db=db)
        if _component_conflict(previous_child, user_id, key, legacy_source):
            raise ValueError("component ownership conflict")
    if np.skills and not children:
        ids = definition["component_identity_map"]
        children = _prepare_children(user_id, np, comp, ids["skills"], ids["mcp"])
    iid = registry.install_id("plugin", LOCAL_PROFILE, key)
    old_edges = registry.components_of(iid, db=db)
    new_edges = component_install_ids(LOCAL_PROFILE, definition)
    for child_key, meta, child_hash, child_comp, original in children:
        cid = registry.install_id("skill", LOCAL_PROFILE, child_key)
        previous = registry.get(cid, db=db)
        if _component_conflict(previous, user_id, key, legacy_source):
            raise ValueError("component ownership conflict")
        registry.upsert(
            profile_id=LOCAL_PROFILE,
            ref=local_ref("skill", child_key),
            display_name=original,
            description=meta.description,
            version=meta.version,
            content_hash=child_hash,
            source="local",
            source_plugin=key,
            enabled=(
                previous.enabled
                if previous and previous.state != "removed"
                else original in np.default_enabled.get("skills", [])
            ),
            payload={
                "owner_user_id": user_id,
                "managed_by": "plugin-manager",
                "from_db": False,
                "shared_installation": user_id is None,
            },
            db=db,
        )
        registry.set_state(cid, "ready", resolved_revision=child_comp.revision, db=db)
    for cid in old_edges.keys() - new_edges.keys():
        registry.mark_removed(cid, db=db)
    previous = registry.get(iid, db=db)
    if previous and previous.state == "removed":
        from datetime import timedelta
        from core.infra.time import as_utc, utc_now

        # A retained removed row is a new installation when installed again.
        # Preserve upgrade identity; invalidate grants/keys from the old install.
        now = utc_now()
        stamp = (
            max(now, as_utc(previous.created_at) + timedelta(microseconds=1))
            if previous.created_at
            else now
        )
        local_publication().stamp_installation(db, iid, stamp)
    registry.upsert(
        profile_id=LOCAL_PROFILE,
        ref=local_ref("plugin", key),
        display_name=np.name,
        description=np.description,
        version=np.version,
        content_hash=digest,
        source="local",
        enabled=previous.enabled if previous and previous.state != "removed" else True,
        payload={
            "owner_user_id": user_id,
            "managed_by": "plugin-manager",
            "from_db": False,
            "shared_installation": user_id is None,
            "components": definition["components"],
            "component_identity_map": definition["component_identity_map"],
            "category": np.category,
            "import_report": definition["import_report"],
        },
        db=db,
    )
    registry.set_components(iid, new_edges, db=db)
    registry.set_state(iid, "ready", resolved_revision=comp.revision, db=db)
    return iid


@serialized
def install(user_id, source_path):
    if not user_id:
        raise PermissionError("authentication required")
    require_root()
    with snapshot(source_path) as root:
        prepared = _prepare(user_id, root)
    iid = registry.install_id("plugin", LOCAL_PROFILE, prepared[1])
    with registry._session() as db:
        existing = registry.get(iid, db=db)
        if existing and existing.state != "removed":
            if (
                existing.payload.get("owner_user_id") != user_id
                or existing.content_hash != prepared[3]
            ):
                raise ValueError(
                    "name_conflict: use update_plugin with install_id and expected_revision"
                )
        else:
            _publish(user_id, prepared, db)
    skill_service._invalidate()
    return get(user_id, iid)


def _claim(db, inst, expected_revision):
    if not expected_revision or inst.resolved_revision != expected_revision:
        raise ValueError("revision_conflict")
    changed = local_publication().claim_revision(db, inst.install_id, expected_revision)
    if changed != 1:
        raise ValueError("revision_conflict")


@serialized
def update(user_id, install_id, source_path, expected_revision):
    inst = _owned(user_id, install_id)
    with snapshot(source_path) as root:
        ids = inst.payload.get("component_identity_map", {})
        prepared = _prepare(
            user_id, root, inst.key, skill_ids=ids.get("skills"), server_ids=ids.get("mcp")
        )
    with registry._session() as db:
        current = _owned(user_id, install_id, db)
        _claim(db, current, expected_revision)
        from core.harness.registry.package_sources import package_upgrade_policy
        pending = package_upgrade_policy().prepare_local(db, current, prepared)
        if pending is not None:
            return pending
        _publish(user_id, prepared, db)
    skill_service._invalidate()
    return get(user_id, install_id)


@serialized
def uninstall(user_id, install_id, expected_revision):
    with registry._session() as db:
        inst = _owned(user_id, install_id, db)
        _claim(db, inst, expected_revision)
        for cid in registry.components_of(install_id, db=db):
            registry.mark_removed(cid, db=db)
        registry.mark_removed(install_id, db=db)
    skill_service._invalidate()
    return {"ok": True, "install_id": install_id, "source": "local", "action": "uninstalled"}


@serialized
def set_presentation(user_id, install_id, values):
    from core.capabilities.plugins.packaging.presentation import validate_icon as _validate_icon

    with registry._session() as db:
        inst = _owned(user_id, install_id, db)
        presentation = dict(inst.payload.get("presentation") or {})
        for key in ("display_name", "category", "icon"):
            if key in values:
                presentation[key] = (
                    _validate_icon(values[key]) if key == "icon" else str(values[key])[:255]
                )
        registry.set_state(
            install_id, inst.state, payload_update={"presentation": presentation}, db=db
        )
    skill_service._invalidate()
    return {"install_id": install_id, **presentation}


@serialized
def set_enabled_for_user(user_id, install_id, enabled):
    with registry._session() as db:
        inst = registry.get(install_id, db=db)
        if (
            not user_id
            or not inst
            or inst.state == "removed"
            or inst.profile_id != "local"
            or inst.kind != "plugin"
        ):
            raise PermissionError("plugin not found")
        if inst.payload.get("shared_installation"):
            overrides = {**inst.payload.get("user_enabled", {}), user_id: bool(enabled)}
            registry.set_state(
                install_id, inst.state, payload_update={"user_enabled": overrides}, db=db
            )
        else:
            _owned(user_id, install_id, db)
            registry.set_enabled(install_id, enabled, db=db)
    skill_service._invalidate()
