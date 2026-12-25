"""List installed plugins and read their full details."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from sqlalchemy import or_
from sqlalchemy.orm import Session

from core.capabilities.constants import SECRETS_FILENAME
from core.capabilities.plugins.management import admin_config as plugin_admin_config
from core.capabilities.plugins.management.lifecycle import _load_plugin
from core.capabilities.plugins.packaging import sources as plugin_sources
from core.capabilities.skills.installation import strip_frontmatter as _strip_frontmatter
from core.db.models import AdminMcpServer, AdminSkill, InstalledPlugin


def list_installed(
    db: Session, owner_user_id: Optional[str], *, include_global: bool = False,
) -> List[Dict[str, Any]]:
    from core.harness.registry import device_catalog
    from core.harness.registry.package_views import enabled as workspace_enabled, workspace_only

    if device_catalog.active():
        return []

    visible = InstalledPlugin.owner_user_id == owner_user_id  # None renders IS NULL
    if include_global:
        visible = or_(visible, InstalledPlugin.owner_user_id.is_(None))
    rows = db.query(InstalledPlugin).filter(visible).order_by(InstalledPlugin.created_at.desc()).all()
    if owner_user_id is not None and include_global:
        global_slugs = {r.slug for r in rows if r.owner_user_id is None}
        rows = [r for r in rows if r.owner_user_id is None or r.slug not in global_slugs]

    all_skill_ids = {s for r in rows for s in plugin_sources.component_keys(r.component_ids or {}, "skills")}
    all_mcp_ids = {m for r in rows for m in plugin_sources.component_keys(r.component_ids or {}, "mcp")}

    callable_skills = (
        {r[0] for r in db.query(AdminSkill.skill_id).filter(AdminSkill.skill_id.in_(all_skill_ids), AdminSkill.dep_status == "ready").all()}
        if all_skill_ids else set()
    )
    servers = db.query(AdminMcpServer).filter(AdminMcpServer.server_id.in_(all_mcp_ids)).all() if all_mcp_ids else []
    callable_mcps = {srv.server_id for srv in servers}
    component_tools = {
        srv.server_id: [t["name"] for t in (srv.tools_json or []) if isinstance(t, dict) and isinstance(t.get("name"), str)]
        for srv in servers
    }
    if all_mcp_ids:
        from core.harness.registry.marketplace_catalog import marketplace_catalog

        callable_mcps.difference_update(marketplace_catalog().suspended_mcp_ids(db, all_mcp_ids))

    if owner_user_id is not None:
        from core.capabilities.catalog.resolver import resolve_all_runtime_enabled

        eff_skills, _, eff_mcps = resolve_all_runtime_enabled(db, owner_user_id)
        enabled_skills, enabled_mcps = set(eff_skills or []), set(eff_mcps or [])
    else:
        enabled_skills = (
            {r[0] for r in db.query(AdminSkill.skill_id).filter(AdminSkill.skill_id.in_(all_skill_ids), AdminSkill.is_enabled.is_(True)).all()}
            if all_skill_ids else set()
        )
        enabled_mcps = {srv.server_id for srv in servers if srv.is_enabled}

    out: List[Dict[str, Any]] = []
    for r in rows:
        cids = r.component_ids or {}
        sk_keys, mc_keys = plugin_sources.component_keys(cids, "skills"), plugin_sources.component_keys(cids, "mcp")
        enabled = any(s in enabled_skills for s in sk_keys) or any(m in enabled_mcps for m in mc_keys) or workspace_enabled(db, r, owner_user_id)
        callable_now = any(s in callable_skills for s in sk_keys) or any(m in callable_mcps for m in mc_keys) or workspace_only(r)
        item = _installed_to_dict(r, enabled=enabled, callable_now=callable_now)
        item["tools"] = sorted({name for mid in item["mcp"] for name in component_tools.get(mid, [])})
        out.append(item)
    return out


def _installed_to_dict(r: InstalledPlugin, *, enabled: bool = True, callable_now: bool = True) -> Dict[str, Any]:
    cids = r.component_ids or {}
    return {
        "install_id": r.install_id, "slug": r.slug, "name": r.name,
        "is_global": r.owner_user_id is None, "version": r.version,
        "description": r.description or "", "category": r.category or "",
        "icon": r.icon, "source": r.source, "enabled": enabled, "callable": callable_now,
        "skills": plugin_sources.component_keys(cids, "skills"),
        "mcp": plugin_sources.component_keys(cids, "mcp"),
        "import_report": r.import_report or {},
        "created_at": r.created_at.isoformat() if r.created_at else None,
        "has_admin_config": plugin_admin_config._has_admin_config_for_slug(r.slug),
    }


def get_installed_detail(db: Session, install_id: str, *, owner_user_id: Optional[str]) -> Dict[str, Any]:
    row = _load_plugin(db, install_id, owner_user_id, "无权查看该插件", allow_global=True)
    cids = row.component_ids or {}
    skill_ids, server_ids = plugin_sources.component_keys(cids, "skills"), plugin_sources.component_keys(cids, "mcp")
    eff_skills: Optional[set] = None
    eff_mcps: Optional[set] = None
    if owner_user_id is not None:
        from core.capabilities.catalog.resolver import resolve_all_runtime_enabled

        es, _, em = resolve_all_runtime_enabled(db, owner_user_id)
        eff_skills, eff_mcps = set(es or []), set(em or [])

    skills_out = [
        {
            "skill_id": s.skill_id, "name": s.display_name or s.skill_id,
            "description": s.description or "", "version": s.version or "",
            "tags": list(s.tags or []),
            "enabled": (s.skill_id in eff_skills) if eff_skills is not None else bool(s.is_enabled),
            "instructions": _strip_frontmatter(s.skill_content),
            "files": sorted(k for k in (s.extra_files or {}) if k != SECRETS_FILENAME),
            "has_secrets": SECRETS_FILENAME in (s.extra_files or {}),
        }
        for s in (db.query(AdminSkill).filter(AdminSkill.skill_id.in_(skill_ids)).all() if skill_ids else ())
    ]
    mcp_out = [
        {
            "server_id": m.server_id, "name": m.display_name or m.server_id,
            "description": m.description or "", "transport": m.transport, "url": m.url,
            "enabled": (m.server_id in eff_mcps) if eff_mcps is not None else bool(m.is_enabled),
            "needs_runtime": m.transport == "stdio", "locked": m.transport == "stdio",
            "tools": [
                {"name": str(t.get("name") or ""), "description": str(t.get("description") or "")}
                for t in (m.tools_json or []) if isinstance(t, dict)
            ],
        }
        for m in (db.query(AdminMcpServer).filter(AdminMcpServer.server_id.in_(server_ids)).all() if server_ids else ())
    ]
    return {
        "install_id": row.install_id, "slug": row.slug, "name": row.name,
        "is_global": row.owner_user_id is None, "version": row.version,
        "description": row.description or "", "category": row.category or "",
        "icon": row.icon, "source": row.source, "import_report": row.import_report or {},
        "skills": skills_out, "mcp": mcp_out,
        "admin_config": plugin_admin_config._admin_config_view(
            plugin_admin_config._admin_config_for_slug(row.slug), with_values=False,
        ),
        "connection": plugin_admin_config.connection_for_slug(row.slug),
    }
