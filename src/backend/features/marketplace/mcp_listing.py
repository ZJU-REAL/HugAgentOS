"""MCP marketplace listing: market items with installed state, list and detail."""
from __future__ import annotations

from typing import Any, Dict, Optional

from core.capabilities.constants import KIND_MCP
from core.foundation.db.models import AdminMcpServer
from core.foundation.infra.exceptions import ResourceNotFoundError
from features.marketplace import (
    edition as ml,
    managed_items,
    mcp_copies,
    mcp_credentials,
    mcp_oauth_clients,
    mcp_org,
    mcp_validation,
    mcp_versions,
)
from features.marketplace.constants import MCP_MARKET_CATEGORIES
from features.marketplace.models import McpMarketInstallation, McpMarketItem, McpMarketVersion
from sqlalchemy.orm import Session

_DETAIL_ONLY_FIELDS = ("tools", "summary", "tool_hash", "url_origin", "supports_admin_credentials", "curated", "deletable", "created_at")


def installed_slug_set(db: Session, owner_user_id: Optional[str]) -> set[str]:
    q = db.query(McpMarketInstallation.slug).filter(McpMarketInstallation.status.in_(["active", "suspended"]))
    q = q.filter(McpMarketInstallation.owner_user_id.is_(None)) if owner_user_id is None else q.filter(McpMarketInstallation.owner_user_id == owner_user_id)
    return {str(r[0]) for r in q.all()}


def item_dict(
    db: Session, item: McpMarketItem, version: McpMarketVersion, *, installed: bool = False, system_provided: bool = False,
    oauth_app_slugs: Optional[set[str]] = None,
) -> Dict[str, Any]:
    """One listing; ``oauth_app_slugs`` is ``admin_client_slugs`` read once for a whole list."""
    auth_schema = list(version.auth_schema or [])
    auth_config = mcp_validation.normalize_auth_config(version.auth_config, auth_schema)
    requires_auth = any(m["type"] != "none" for m in auth_config["methods"])
    managed_by_admin = bool(mcp_credentials.admin_managed_credential_headers(db, item, version, auth_method=str(auth_config["default_method"])))
    if auth_config["credential_mode"] == "auto":
        auth_config["credential_mode"] = "admin" if managed_by_admin else "installer"
    auth_config = mcp_oauth_clients.present_oauth_methods(
        auth_config,
        configured=(
            mcp_oauth_clients.has_admin_client(db, item.slug)
            if oauth_app_slugs is None else item.slug in oauth_app_slugs
        ),
    )
    managed_by = managed_items.managed_by(version)
    desc = item.description or ""
    tools = list(version.tools_json or [])
    return {
        "slug": item.slug, "display_name": item.display_name, "description": desc, "summary": desc,
        "user_intro": item.user_intro or "", "category": item.category, "tags": list(item.tags or []),
        "icon": item.icon or "", "publisher_name": item.publisher_name or "", "source": item.source,
        "version": version.version, "version_id": version.version_id, "transport": version.transport,
        "url_origin": "" if managed_by else mcp_validation.safe_origin(version.url),
        "managed_by": managed_by, "auth_schema": auth_schema, "auth_config": auth_config,
        "requires_auth": requires_auth, "credentials_managed_by_admin": managed_by_admin,
        "supports_admin_credentials": bool(mcp_credentials.admin_credential_source(db, item, version)),
        "curated": version.approved_by == "system-curated",
        "requires_user_credentials": requires_auth and not managed_by_admin,
        "tools": tools, "tool_count": len(tools), "tool_hash": version.tool_hash,
        "listing_notice": dict(version.listing_notice or {}), "status": item.status,
        "status_reason": item.status_reason or "",
        "last_verified_at": item.last_verified_at.isoformat() if item.last_verified_at else None,
        "installed": installed, "system_provided": system_provided, "deletable": True,
        "created_at": item.created_at.isoformat() if item.created_at else None,
        "updated_at": item.updated_at.isoformat() if item.updated_at else None,
    }


def list_market_items(
    db: Session, *, owner_user_id: Optional[str], viewer_user_id: Optional[str],
    include_disabled: bool = False, summary: bool = False, include_org: bool = False,
) -> Dict[str, Any]:
    q = db.query(McpMarketItem).filter(McpMarketItem.deleted_at.is_(None))
    if not include_disabled:
        q = q.filter(McpMarketItem.status == "active")
    rows = q.order_by(McpMarketItem.updated_at.desc(), McpMarketItem.slug).all()
    installed, system_provided = installed_slug_set(db, owner_user_id), mcp_copies.system_server_ids(db)
    vids = [r.latest_version_id for r in rows if r.latest_version_id]
    versions = {v.version_id: v for v in (db.query(McpMarketVersion).filter(McpMarketVersion.version_id.in_(vids)).all() if vids else [])}
    source_ids = {v.source_server_id for v in versions.values() if v.source_server_id}
    # Kept referenced: item_dict looks these servers up in the session one by one.
    sources = db.query(AdminMcpServer).filter(AdminMcpServer.server_id.in_(source_ids)).all() if source_ids else []
    oauth_app_slugs = mcp_oauth_clients.admin_client_slugs(db)
    items = [
        item_dict(db, r, versions.get(r.latest_version_id) or mcp_versions.version_for_item(db, r),
                  installed=r.slug in installed, system_provided=r.slug in system_provided, oauth_app_slugs=oauth_app_slugs)
        for r in rows
    ]
    del sources
    if include_org:
        items.extend(mcp_org.list_org_items(db, viewer_user_id))
    if summary:
        for it in items:
            for key in _DETAIL_ONLY_FIELDS:
                it.pop(key, None)
            it["user_intro"] = ""
    items = ml.annotate_and_filter(db, KIND_MCP, items, id_key="slug", include_disabled=include_disabled, viewer_user_id=viewer_user_id)
    categories = [c for c in MCP_MARKET_CATEGORIES if any(i["category"] == c for i in items)]
    return {"items": items, "categories": categories}


def get_market_item(
    db: Session, slug: str, *, owner_user_id: Optional[str], viewer_user_id: Optional[str], admin: bool = False,
) -> Dict[str, Any]:
    if not admin and mcp_org.is_org_slug(slug):
        ml.ensure_item_visible(db, KIND_MCP, slug, viewer_user_id, resource="mcp_market_item")
        data = mcp_org.get_org_item(db, slug, viewer_user_id)
    else:
        item = db.query(McpMarketItem).filter(McpMarketItem.slug == slug).first()
        if not item or (not admin and item.status != "active"):
            raise ResourceNotFoundError("mcp_market_item", slug)
        if not admin:
            ml.ensure_item_visible(db, KIND_MCP, slug, viewer_user_id, resource="mcp_market_item")
        data = item_dict(
            db, item, mcp_versions.version_for_item(db, item),
            installed=slug in installed_slug_set(db, owner_user_id),
            system_provided=slug in mcp_copies.system_server_ids(db),
        )
    state = ml.annotate_and_filter(db, KIND_MCP, [data], id_key="slug", include_disabled=admin, viewer_user_id=viewer_user_id)
    if not state:
        raise ResourceNotFoundError("mcp_market_item", slug)
    return state[0]
