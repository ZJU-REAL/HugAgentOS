"""List installed plugins and read their full details."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.capabilities.catalog import resolver
from core.capabilities.constants import SECRETS_FILENAME
from core.capabilities.plugins.management import admin_config as plugin_admin_config
from core.capabilities.plugins.management.lifecycle import load_installation
from core.capabilities.plugins.packaging import sources as plugin_sources
from core.capabilities.skills.installation import strip_frontmatter
from core.foundation.db.models import AdminMcpServer, AdminSkill, InstalledPlugin
from core.foundation.harness.registry import device_catalog
from core.foundation.harness.registry.packages import enabled as workspace_enabled
from core.foundation.harness.registry.packages import marketplace_catalog, workspace_only
from sqlalchemy import or_
from sqlalchemy.orm import Session


def _component_keys(row: InstalledPlugin) -> Tuple[List[str], List[str]]:
    """``(skill ids, MCP server ids)`` of an installation."""
    components = row.component_ids or {}
    return (
        plugin_sources.component_keys(components, "skills"),
        plugin_sources.component_keys(components, "mcp"),
    )


def _shown_fields(row: InstalledPlugin) -> Dict[str, Any]:
    return {
        "install_id": row.install_id,
        "slug": row.slug,
        "name": row.name,
        "is_global": row.owner_user_id is None,
        "version": row.version,
        "description": row.description or "",
        "category": row.category or "",
        "icon": row.icon,
        "source": row.source,
    }


def _component_states(
    db: Session, skill_ids: set, mcp_ids: set, owner_user_id: Optional[str]
) -> Tuple[set, set, Dict[str, List[str]]]:
    """``(switched on, able to run, tool names by server)``; components are ``(kind, id)``."""
    skills: Sequence[Any] = ()
    servers: Sequence[Any] = ()
    if skill_ids:
        skills = (
            db.query(AdminSkill.skill_id, AdminSkill.is_enabled, AdminSkill.dep_status)
            .filter(AdminSkill.skill_id.in_(skill_ids))
            .all()
        )
    if mcp_ids:
        servers = (
            db.query(AdminMcpServer.server_id, AdminMcpServer.is_enabled, AdminMcpServer.tools_json)
            .filter(AdminMcpServer.server_id.in_(mcp_ids))
            .all()
        )
    suspended = marketplace_catalog().suspended_mcp_ids(db, mcp_ids) if mcp_ids else ()
    if owner_user_id is not None:
        on_skills, _, on_mcps = resolver.resolve_all_runtime_enabled(db, owner_user_id)
    else:
        on_skills = [s.skill_id for s in skills if s.is_enabled]
        on_mcps = [m.server_id for m in servers if m.is_enabled]
    enabled = {("skill", s) for s in on_skills or ()} | {("mcp", m) for m in on_mcps or ()}
    runnable = {("skill", s.skill_id) for s in skills if s.dep_status == "ready"}
    runnable |= {("mcp", m.server_id) for m in servers if m.server_id not in suspended}
    tools = {
        m.server_id: [
            tool["name"]
            for tool in (m.tools_json or [])
            if isinstance(tool, dict) and isinstance(tool.get("name"), str)
        ]
        for m in servers
    }
    return enabled, runnable, tools


def list_installed(
    db: Session,
    owner_user_id: Optional[str],
    *,
    include_global: bool = False,
) -> List[Dict[str, Any]]:
    if device_catalog.active():
        return []

    visible = InstalledPlugin.owner_user_id == owner_user_id  # None renders IS NULL
    if include_global:
        visible = or_(visible, InstalledPlugin.owner_user_id.is_(None))
    rows = (
        db.query(InstalledPlugin).filter(visible).order_by(InstalledPlugin.created_at.desc()).all()
    )
    if owner_user_id is not None and include_global:
        global_slugs = {r.slug for r in rows if r.owner_user_id is None}
        rows = [r for r in rows if r.owner_user_id is None or r.slug not in global_slugs]

    keys = [_component_keys(r) for r in rows]
    enabled, runnable, tools = _component_states(
        db,
        {s for skill_ids, _ in keys for s in skill_ids},
        {m for _, mcp_ids in keys for m in mcp_ids},
        owner_user_id,
    )
    items = []
    for r, (skill_ids, mcp_ids) in zip(rows, keys):
        parts = {("skill", s) for s in skill_ids} | {("mcp", m) for m in mcp_ids}
        items.append(
            {
                **_shown_fields(r),
                "enabled": bool(enabled & parts) or workspace_enabled(db, r, owner_user_id),
                "callable": bool(runnable & parts) or workspace_only(r),
                "skills": skill_ids,
                "mcp": mcp_ids,
                "import_report": r.import_report or {},
                "created_at": r.created_at.isoformat() if r.created_at else None,
                "has_admin_config": plugin_admin_config.declares_admin_config(r.slug),
                "tools": sorted({name for m in mcp_ids for name in tools.get(m, ())}),
            }
        )
    return items


def get_installed_detail(
    db: Session, install_id: str, *, owner_user_id: Optional[str]
) -> Dict[str, Any]:
    row = load_installation(db, install_id, owner_user_id, "无权查看该插件", allow_global=True)
    skill_ids, server_ids = _component_keys(row)
    eff_skills: Optional[set] = None
    eff_mcps: Optional[set] = None
    if owner_user_id is not None:
        es, _, em = resolver.resolve_all_runtime_enabled(db, owner_user_id)
        eff_skills, eff_mcps = set(es or []), set(em or [])

    skills_out = [
        {
            "skill_id": s.skill_id,
            "name": s.display_name or s.skill_id,
            "description": s.description or "",
            "version": s.version or "",
            "tags": list(s.tags or []),
            "enabled": (s.skill_id in eff_skills) if eff_skills is not None else bool(s.is_enabled),
            "instructions": strip_frontmatter(s.skill_content),
            "files": sorted(k for k in (s.extra_files or {}) if k != SECRETS_FILENAME),
            "has_secrets": SECRETS_FILENAME in (s.extra_files or {}),
        }
        for s in (
            db.query(AdminSkill).filter(AdminSkill.skill_id.in_(skill_ids)).all()
            if skill_ids
            else ()
        )
    ]
    mcp_out = [
        {
            "server_id": m.server_id,
            "name": m.display_name or m.server_id,
            "description": m.description or "",
            "transport": m.transport,
            "url": m.url,
            "enabled": (m.server_id in eff_mcps) if eff_mcps is not None else bool(m.is_enabled),
            "needs_runtime": m.transport == "stdio",
            "locked": m.transport == "stdio",
            "tools": [
                {"name": str(t.get("name") or ""), "description": str(t.get("description") or "")}
                for t in (m.tools_json or [])
                if isinstance(t, dict)
            ],
        }
        for m in (
            db.query(AdminMcpServer).filter(AdminMcpServer.server_id.in_(server_ids)).all()
            if server_ids
            else ()
        )
    ]
    return {
        **_shown_fields(row),
        "import_report": row.import_report or {},
        "skills": skills_out,
        "mcp": mcp_out,
        "admin_config": plugin_admin_config.admin_config_view(
            plugin_admin_config.admin_config_for_slug(row.slug),
            with_values=False,
        ),
        "connection": plugin_admin_config.connection_for_slug(row.slug),
    }
