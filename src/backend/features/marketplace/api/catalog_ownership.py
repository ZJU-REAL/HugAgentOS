"""Business database catalog ownership and component visibility queries."""
import logging
from typing import Any, Dict, List

logger = logging.getLogger(__name__)


def _load_owned_capability_items(db, user_id: str) -> tuple:
    """Load a user's self-added private skills / MCPs as catalog items (owner='self')."""
    from core.capabilities.catalog.details import resolve_skill_detail
    from core.capabilities.skills.icons import get_skill_icons
    from core.foundation.db.models import AdminMcpServer, AdminSkill
    from features.marketplace.models import McpMarketInstallation
    from sqlalchemy.orm import defer

    skill_items: List[Dict[str, Any]] = []
    mcp_items: List[Dict[str, Any]] = []
    icons = get_skill_icons(db)
    try:
        market_sids = {str(r[0]) for r in db.query(McpMarketInstallation.server_id).filter(McpMarketInstallation.owner_user_id == user_id).all()}
        # The catalog lists skills; their attachments are never needed here.
        owned = db.query(AdminSkill).options(defer(AdminSkill.extra_files)).filter(AdminSkill.owner_user_id == user_id)
        for row in owned.order_by(AdminSkill.updated_at.desc()).all():
            desc = row.description or ""
            skill_items.append({
                "id": row.skill_id, "kind": "tool_bundle", "name": row.display_name,
                "description": desc, "desc": desc, "enabled": bool(row.is_enabled),
                "version": row.version or "1.0.0", "config": {"tags": row.tags or []},
                "tags": row.tags or [], "detail": resolve_skill_detail(row.user_intro, row.skill_content or ""),
                "icon": icons.get(row.skill_id, ""), "owner": "self", "deletable": True,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            })
    except Exception as exc:
        logger.warning("Failed to load owned skills for %s: %s", user_id, exc)

    try:
        from features.marketplace.mcp_copies import is_superseded, system_server_ids
        system_ids = system_server_ids(db)
        for row in db.query(AdminMcpServer).filter(AdminMcpServer.owner_user_id == user_id).order_by(AdminMcpServer.sort_order).all():
            extra = dict(row.extra_config or {})
            desc = row.description or ""
            mcp_items.append({
                "id": row.server_id, "kind": "mcp_server", "name": row.display_name,
                "description": desc, "desc": desc, "enabled": bool(row.is_enabled),
                "version": "1", "config": {"server": row.server_id}, "icon": row.icon or "",
                "tools": [t["name"] for t in (row.tools_json or []) if isinstance(t, dict) and isinstance(t.get("name"), str)],
                "detail": row.user_intro or "", "owner": "self", "deletable": True,
                "created_at": row.created_at.isoformat() if row.created_at else None,
                "marketplace_installed": bool(extra.get("market_slug")) or row.server_id in market_sids,
                "superseded_by_system": is_superseded(row, system_ids),
                "managed_by": extra.get("managed_by"),
            })
    except Exception as exc:
        logger.warning("Failed to load owned MCP servers for %s: %s", user_id, exc)

    return skill_items, mcp_items


def _plugin_component_ids(db) -> tuple:
    """Skill / MCP id sets belonging to plugin components (DB source_plugin + builtin bundle scan)."""
    from core.foundation.db.models import AdminMcpServer, AdminSkill

    skill_ids, mcp_ids = set(), set()
    try:
        skill_ids = {r[0] for r in db.query(AdminSkill.skill_id).filter(AdminSkill.source_plugin.isnot(None)).all()}
        mcp_ids = {r[0] for r in db.query(AdminMcpServer.server_id).filter(AdminMcpServer.source_plugin.isnot(None)).all()}
    except Exception as exc:  # noqa: BLE001
        logger.warning("plugin component id load failed: %s", exc)
    try:
        from core.capabilities.plugins.management import builtin_plugin_component_ids
        fs_skills, fs_mcps = builtin_plugin_component_ids()
        skill_ids |= fs_skills
        mcp_ids |= fs_mcps
    except Exception as exc:  # noqa: BLE001
        logger.warning("builtin plugin component id scan failed: %s", exc)
    return skill_ids, mcp_ids


def _is_owned_capability(db, user_id: str, kind: str, item_id: str) -> bool:
    """Whether the item is a private skill/mcp self-added by the current user."""
    from core.foundation.db.models import AdminMcpServer, AdminSkill

    target = {"skill": (AdminSkill, AdminSkill.skill_id), "mcp": (AdminMcpServer, AdminMcpServer.server_id)}.get(kind)
    if target is None:
        return False
    model, id_col = target
    try:
        return db.query(id_col).filter(id_col == item_id, model.owner_user_id == user_id).first() is not None
    except Exception:
        return False
