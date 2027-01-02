"""Organization connectors in the user-facing MCP marketplace.

Connectors an administrator configured directly (platform built-ins and servers
added by address) have no marketplace item, so they are listed here:

* enabled by the administrator: provided to everyone, shown as installed;
* disabled by the administrator: not provided by default; a user installs it
  for themselves, which records a marked per-user override
  (``OVERRIDE_MARKET_INSTALLED``).  Only that mark lifts the administrator's
  disable lock in the catalog and runtime resolution, so earlier plain
  toggles do not bring a disabled connector back.

Uninstalling is the existing personal switch: turning it off hides it again.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from core.capabilities.catalog.overrides import CatalogService, market_installed
from core.capabilities.constants import (
    KIND_MCP,
    OVERRIDE_MARKET_INSTALLED,
)
from core.capabilities.catalog.public_catalog import DEFAULT_MCP_ICONS
from core.capabilities.mcp.configured_servers import mcp_owner
from core.capabilities.mcp.builtin_specs import is_removed_builtin_mcp_server
from core.foundation.config.user_intros import MCP_SERVER_USER_INTROS
from core.foundation.db.models import AdminMcpServer
from core.foundation.infra.exceptions import ResourceNotFoundError
from features.marketplace import edition as ml
from features.marketplace.api.catalog_ownership import _plugin_component_ids
from features.marketplace.constants import MCP_MARKET_CATEGORIES
from features.marketplace.mcp_validation import normalize_auth_config
from features.marketplace.models import McpMarketInstallation

SLUG_PREFIX = "server:"
_CATEGORY = MCP_MARKET_CATEGORIES[-1]  # 通用工具


def is_org_slug(slug: str) -> bool:
    return slug.startswith(SLUG_PREFIX)


def _org_rows(db: Session, server_id: Optional[str] = None) -> List[AdminMcpServer]:
    """Global connectors without a market item of their own.

    Market-linked servers (see ``mcp_copies``) are listed through their item;
    source templates, plugin and feature-owned connectors are not organization
    connectors.
    """
    query = db.query(AdminMcpServer).filter(
        AdminMcpServer.owner_user_id.is_(None),
        AdminMcpServer.source_plugin.is_(None),
        ~AdminMcpServer.server_id.in_(
            select(McpMarketInstallation.server_id).where(McpMarketInstallation.server_id.isnot(None))
        ),
    )
    if server_id is not None:
        query = query.filter(AdminMcpServer.server_id == server_id)
    plugin_ids = _plugin_component_ids(db)[1]
    rows = []
    for row in query.order_by(AdminMcpServer.sort_order, AdminMcpServer.server_id).all():
        extra = row.extra_config or {}
        if (
            row.server_id in plugin_ids
            or extra.get("market_item") or extra.get("market_slug") or extra.get("market_source_only")
            or mcp_owner(extra)
            or is_removed_builtin_mcp_server(row.server_id, source_plugin=row.source_plugin)
        ):
            continue
        rows.append(row)
    return rows


def _overrides(db: Session, user_id: Optional[str]) -> Dict[str, Dict[str, Any]]:
    if not user_id:
        return {}
    rows = CatalogService(db).get_user_overrides(user_id, "mcp")["mcps"]
    return {str(row["id"]): row for row in rows}


def _item(row: AdminMcpServer, override: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    # Already usable by this user: the market shows "open", not "install".
    available = bool(row.is_enabled) or market_installed(override)
    tools = row.tools_json or []
    return {
        "slug": f"{SLUG_PREFIX}{row.server_id}",
        "display_name": row.display_name or row.server_id,
        "description": row.description or "",
        "summary": row.description or "",
        "user_intro": row.user_intro or MCP_SERVER_USER_INTROS.get(row.server_id, ""),
        "category": _CATEGORY,
        "tags": [],
        "icon": row.icon or DEFAULT_MCP_ICONS.get(row.server_id, ""),
        "publisher_name": "管理员",
        "source": "admin",
        "version": "",
        "version_id": "",
        "transport": row.transport,
        "url_origin": "",
        "managed_by": None,
        "auth_schema": [],
        "auth_config": normalize_auth_config({"credential_mode": "admin"}, []),
        "requires_auth": False,
        "credentials_managed_by_admin": True,
        "supports_admin_credentials": False,
        "requires_user_credentials": False,
        "tools": tools,
        "tool_count": len(tools),
        "tool_hash": "",
        "listing_notice": {},
        "status": "active",
        "status_reason": "",
        "last_verified_at": None,
        "installed": available,
        "system_provided": available,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def list_org_items(db: Session, user_id: Optional[str]) -> List[Dict[str, Any]]:
    overrides = _overrides(db, user_id)
    return [_item(row, overrides.get(row.server_id)) for row in _org_rows(db)]


def _org_row(db: Session, slug: str) -> AdminMcpServer:
    rows = _org_rows(db, slug[len(SLUG_PREFIX):]) if is_org_slug(slug) else []
    if not rows:
        raise ResourceNotFoundError("mcp_market_item", slug)
    return rows[0]


def get_org_item(db: Session, slug: str, user_id: Optional[str]) -> Dict[str, Any]:
    row = _org_row(db, slug)
    return _item(row, _overrides(db, user_id).get(row.server_id))


def install_org_item(db: Session, slug: str, user_id: str) -> Dict[str, Any]:
    """Turn a organization connector on for one user, even when the admin left it off."""
    from core.capabilities.catalog.resolver import invalidate_after_override

    ml.ensure_item_visible(db, KIND_MCP, slug, user_id, resource="mcp_market_item")
    row = _org_row(db, slug)
    override = _overrides(db, user_id).get(row.server_id) or {}
    config = {**(override.get("config") or {}), OVERRIDE_MARKET_INSTALLED: True}
    CatalogService(db).update_override(
        user_id=user_id, kind="mcp", item_id=row.server_id, enabled=True, config=config
    )
    invalidate_after_override(user_id)
    return {"server_id": row.server_id, "action": "installed", "system_provided": True}
