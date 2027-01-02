"""Install plugins from the marketplace, a directory or a zip, and bootstrap the defaults."""

from __future__ import annotations

import base64
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from core.capabilities.constants import DEFAULT_BOOTSTRAP_MARKER_ID, DEFAULT_BOOTSTRAP_PLUGIN_SLUGS
from core.capabilities.mcp.oauth import user_grants
from core.capabilities.plugins.management import change_effects
from core.capabilities.plugins.management import components as plugin_components
from core.capabilities.plugins.management import details as plugin_details
from core.capabilities.plugins.management import market_packages
from core.capabilities.plugins.packaging import sources as plugin_sources
from core.capabilities.plugins.packaging.archive import extract_plugin_zip
from core.capabilities.plugins.packaging.importer import normalize_plugin_dir
from core.capabilities.plugins.packaging.models import NormalizedPlugin
from core.capabilities.plugins.packaging.runtime_assets import retain
from core.capabilities.skills.store import write as skill_store
from core.foundation.db.models import AdminMcpServer, AdminSkill, ContentBlock, InstalledPlugin
from core.foundation.harness.registry.build_governance import (
    resolve_plugin_import_ontology_validation,
)
from core.foundation.harness.registry.host_runtime import provision_plugin_assets as provision_for
from core.foundation.harness.registry.packages import (
    marketplace_catalog,
    package_source,
    package_upgrade_policy,
)
from core.foundation.infra.exceptions import ResourceNotFoundError
from core.foundation.infra.time import utc_now
from sqlalchemy.orm import Session, load_only
from sqlalchemy.orm.attributes import flag_modified

logger = logging.getLogger(__name__)


@dataclass
class _Components:
    """What an installation holds, and how each part got there."""

    skill_ids: List[str] = field(default_factory=list)
    server_ids: List[str] = field(default_factory=list)
    imported: List[Dict[str, str]] = field(default_factory=list)
    adapted: List[Dict[str, str]] = field(default_factory=list)


def _apply_components(
    db: Session,
    np: NormalizedPlugin,
    *,
    owner_user_id: Optional[str],
    secrets: Dict[str, str],
    validate_ontology_build: bool,
) -> _Components:
    """Upsert the package's skills (minus those excluded in the marketplace) and MCP servers."""
    out = _Components()
    default_skills = set(np.default_enabled.get("skills") or [])
    default_mcp = set(np.default_enabled.get("mcp") or [])
    excluded = plugin_details.get_market_skill_exclusions(db, np.slug)
    skills = [sk for sk in np.skills if sk.name not in excluded]
    target = plugin_components.InstallTarget(
        slug=np.slug,
        owner_user_id=owner_user_id,
        secrets=secrets,
        required_secrets=np.required_secrets,
        sibling_ids={
            sk.name: plugin_sources.make_skill_id(np.slug, sk.name, owner_user_id) for sk in skills
        },
        validate_ontology_build=validate_ontology_build,
    )
    for sk in skills:
        enabled = sk.name in default_skills or not default_skills
        sid = plugin_components.apply_skill(db, sk, target, enabled=enabled)
        out.skill_ids.append(sid)
        out.imported.append({"type": "skill", "id": sid, "name": sk.name})

    for mc in np.mcp:
        sid = plugin_components.apply_mcp(db, mc, target, enabled=mc.name in default_mcp)
        out.server_ids.append(sid)
        entry = {"type": "mcp", "id": sid, "name": mc.name}
        if mc.needs_runtime:
            out.adapted.append({**entry, "note": mc.note or "stdio MCP 已装上但禁用，需运行时"})
        else:
            out.imported.append(entry)
    return out


def _remove_stale_components(
    db: Session,
    slug: str,
    owner_user_id: Optional[str],
    previous: Dict[str, Any],
    current: _Components,
) -> List[str]:
    """Delete components of the previous version that the new manifest dropped.

    A plugin update is a replacement of its declared component set; otherwise retired
    tools/skills remain visible forever. Returns the removed skill ids.
    """
    stale_skill_ids = set(plugin_sources.component_keys(previous, "skills")) - set(
        current.skill_ids
    )
    stale_server_ids = set(plugin_sources.component_keys(previous, "mcp")) - set(current.server_ids)
    removed_skill_ids: List[str] = []
    if stale_skill_ids:
        removed_skill_ids = skill_store.delete(
            db,
            db.query(AdminSkill)
            .options(load_only(AdminSkill.skill_id))  # not the attachments
            .filter(
                AdminSkill.skill_id.in_(stale_skill_ids),
                AdminSkill.source_plugin == slug,
                AdminSkill.owner_user_id == owner_user_id,  # None renders IS NULL
            )
            .all(),
        )
    if stale_server_ids:
        user_grants.forget(db, stale_server_ids)
        (
            db.query(AdminMcpServer)
            .filter(
                AdminMcpServer.server_id.in_(stale_server_ids),
                AdminMcpServer.source_plugin == slug,
                AdminMcpServer.owner_user_id == owner_user_id,
            )
            .delete(synchronize_session=False)
        )
    return removed_skill_ids


def _save_installation(
    db: Session,
    existing: Optional[InstalledPlugin],
    install_id: str,
    fields: Dict[str, Any],
    created_by: Optional[str],
) -> str:
    """Write the installation record; returns ``installed`` or ``updated``."""
    now = utc_now()
    fields = {**fields, "updated_at": now}
    if existing is None:
        db.add(
            InstalledPlugin(install_id=install_id, created_at=now, created_by=created_by, **fields)
        )
        return "installed"
    for key, val in fields.items():
        setattr(existing, key, val)
    for col in ("component_ids", "import_report", "ui_contributions"):
        flag_modified(existing, col)
    return "updated"


def _record_fields(
    db: Session,
    np: NormalizedPlugin,
    owner_user_id: Optional[str],
    source: str,
    component_ids: Dict[str, List[str]],
    import_report: Dict[str, Any],
) -> Dict[str, Any]:
    # Display metadata configured in the market (DB override → builtin seed) wins over
    # whatever the manifest carried.
    market_meta = marketplace_catalog().plugin_metadata(db, np.slug)
    return dict(
        slug=np.slug,
        name=market_meta.get("display_name") or np.name,
        version=np.version,
        description=np.description,
        category=market_meta.get("category") or np.category,
        icon=market_meta.get("icon") or np.icon,
        owner_user_id=owner_user_id,
        source=source,
        component_ids=component_ids,
        import_report=import_report,
        # Reinstall/upgrade re-reads the manifest, so a plugin that dropped its
        # ``ui`` block correctly ends up with NULL here and loses its interface.
        ui_contributions=np.ui,
    )


def _publish_to_device(install_id: str, np: NormalizedPlugin, fields: Dict[str, Any]) -> None:
    """On a desktop: the plugin in the local store, and the assets it needs on this machine."""
    shown = ("slug", "name", "version", "description", "category", "icon")
    change_effects.project_plugin_to_store(
        {
            "install_id": install_id,
            **{key: fields[key] for key in shown},
            "components": fields["component_ids"],
            "ui_contributions": np.ui,
            "connection": np.connection,
            "import_report": fields["import_report"],
        },
        owner_user_id=fields["owner_user_id"],
    )
    # 插件在本机需要的资产（如站点插件的建站模板）跟着插件走：装到哪台机器上，就在
    # 哪台机器上铺。云端同步装的那条走 features.desktop.bridge.bundles 的发布钩子，同一张表。
    provision_for(np.slug)


def apply_normalized(
    db: Session,
    np: NormalizedPlugin,
    *,
    owner_user_id: Optional[str],
    secrets: Dict[str, str],
    source: str,
    created_by: Optional[str] = None,
    approved_revision: Optional[str] = None,
    before_commit: Optional[Callable[[], None]] = None,
) -> Dict[str, Any]:
    """Persist a NormalizedPlugin and return the installation result (including the import_report).

    ``before_commit`` changes the installed rows further in the same transaction.
    """
    policy = package_upgrade_policy()
    policy.lock_configuration(db)
    db.expire_all()
    install_id = plugin_sources.make_plugin_install_id(np.slug, owner_user_id)
    existing = db.query(InstalledPlugin).filter(InstalledPlugin.install_id == install_id).first()
    try:
        staged = policy.prepare(db, existing, np, source, approved_revision)
    except BaseException:
        db.rollback()
        raise
    if staged is not None:
        return staged
    previous_component_ids = dict(existing.component_ids or {}) if existing is not None else {}
    ontology_policy = resolve_plugin_import_ontology_validation(db, owner_user_id)
    components = _apply_components(
        db,
        np,
        owner_user_id=owner_user_id,
        secrets=secrets,
        validate_ontology_build=ontology_policy.enabled,
    )
    import_report = {
        "imported": components.imported,
        "adapted": components.adapted,
        "dropped": np.dropped,
    }
    if np.package_dir and np.ui:
        import_report["package_revision"] = retain(db, Path(np.package_dir))
    removed_skill_ids = _remove_stale_components(
        db, np.slug, owner_user_id, previous_component_ids, components
    )

    component_ids = {"skills": components.skill_ids, "mcp": components.server_ids, "prompts": []}
    fields = _record_fields(db, np, owner_user_id, source, component_ids, import_report)
    action = _save_installation(db, existing, install_id, fields, created_by)
    if before_commit is not None:
        db.flush()
        before_commit()
    db.commit()
    change_effects.refresh_after_change(owner_user_id, removed_skill_ids)
    _publish_to_device(install_id, np, fields)
    logger.info(
        "plugin_%s: slug=%s kind=%s owner=%s skills=%d mcp=%d dropped=%d "
        "ontology_validation=%s forced=%s",
        action,
        np.slug,
        np.kind,
        owner_user_id or "global",
        len(components.skill_ids),
        len(components.server_ids),
        len(np.dropped),
        ontology_policy.enabled,
        ontology_policy.forced,
    )
    return {
        "install_id": install_id,
        "slug": np.slug,
        "name": np.name,
        "kind": np.kind,
        "action": action,
        "import_report": import_report,
    }


def install_plugin(
    db: Session,
    slug: str,
    *,
    owner_user_id: Optional[str],
    secrets: Optional[Dict[str, str]] = None,
    created_by: Optional[str] = None,
) -> Dict[str, Any]:
    """Install a marketplace plugin package (filesystem default / marketplace, or a DB-published marketplace package)."""
    plugin_dir = plugin_sources.resolve_plugin_dir(slug)
    row = market_packages.market_row(db, slug) if plugin_dir is None else None
    if plugin_dir is None and row is None:
        raise ResourceNotFoundError("plugin", slug)
    raw = package_source("marketplace").archive(db, slug)
    if raw is None:
        if plugin_dir is not None:
            return apply_normalized(
                db,
                normalize_plugin_dir(plugin_dir),
                owner_user_id=owner_user_id,
                secrets=secrets or {},
                source="builtin",
                created_by=created_by,
            )
        raw = base64.b64decode(row.package_b64)
    return import_plugin_from_zip(
        db, raw, owner_user_id=owner_user_id, secrets=secrets, created_by=created_by
    )


def ensure_default_plugins_bootstrapped(db: Session) -> bool:
    """Install the CE default plugin set exactly once for a persistent DB.

    The marker is deliberately independent from the current installation rows:
    after the first successful bootstrap, uninstalling a default plugin is a
    user choice and must survive backend/container restarts. A partial failure
    writes no marker, so the next startup idempotently retries the complete set.

    Returns ``True`` only when this call completes the first bootstrap.
    """
    if db.get(ContentBlock, DEFAULT_BOOTSTRAP_MARKER_ID) is not None:
        return False

    try:
        for slug in DEFAULT_BOOTSTRAP_PLUGIN_SLUGS:
            install_plugin(db, slug, owner_user_id=None, created_by="system_bootstrap")
    except Exception:
        db.rollback()
        raise

    db.add(
        ContentBlock(
            id=DEFAULT_BOOTSTRAP_MARKER_ID,
            payload={"version": 1, "plugins": list(DEFAULT_BOOTSTRAP_PLUGIN_SLUGS)},
            updated_by="system_bootstrap",
        )
    )
    db.commit()
    return True


def import_plugin(
    db: Session,
    plugin_dir: Path,
    *,
    owner_user_id: Optional[str],
    secrets: Optional[Dict[str, str]] = None,
    created_by: Optional[str] = None,
    before_commit: Optional[Callable[[], None]] = None,
) -> Dict[str, Any]:
    """Import an external plugin directory (native / Claude Code / Codex), persist it, and return the import_report."""
    np = normalize_plugin_dir(plugin_dir)
    source = {"claude": "imported_claude", "codex": "imported_codex"}.get(np.kind, "builtin")
    return apply_normalized(
        db,
        np,
        owner_user_id=owner_user_id,
        secrets=secrets or {},
        source=source,
        created_by=created_by,
        before_commit=before_commit,
    )


def import_plugin_from_zip(
    db: Session,
    raw: bytes,
    *,
    owner_user_id: Optional[str],
    secrets: Optional[Dict[str, str]] = None,
    created_by: Optional[str] = None,
) -> Dict[str, Any]:
    """Import a plugin from uploaded zip bytes (extract → locate root → import_plugin). Shared by user and admin uploads."""
    with extract_plugin_zip(raw) as plugin_root:
        return import_plugin(
            db,
            plugin_root,
            owner_user_id=owner_user_id,
            secrets=secrets,
            created_by=created_by,
        )
