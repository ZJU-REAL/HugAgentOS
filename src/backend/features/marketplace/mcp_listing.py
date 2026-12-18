"""MCP marketplace listing: market items with installed state, list and detail."""
from __future__ import annotations
from features.marketplace import managed_items
from typing import Any, Dict, Optional
from features.marketplace.models import McpMarketInstallation, McpMarketItem, McpMarketVersion
from core.infra.exceptions import ResourceNotFoundError
from features.marketplace import edition as ml
from sqlalchemy.orm import Session
from features.marketplace import mcp_org
from features.marketplace import mcp_copies
from features.marketplace import mcp_credentials
from features.marketplace import mcp_oauth_clients
from features.marketplace import mcp_validation
from features.marketplace import mcp_versions
from core.capabilities.constants import KIND_MCP
from features.marketplace.constants import MCP_MARKET_CATEGORIES

# Dropped from ``list_market_items(summary=True)``; ``summary`` duplicates ``description``.
_DETAIL_ONLY_FIELDS = ("tools", "summary", "tool_hash", "url_origin", "supports_admin_credentials", "curated", "deletable", "created_at")


def installed_slug_set(db: Session, owner_user_id: Optional[str]) -> set[str]:
    query = db.query(McpMarketInstallation.slug).filter(
        McpMarketInstallation.status.in_(["active", "suspended"])
    )
    query = (
        query.filter(McpMarketInstallation.owner_user_id.is_(None))
        if owner_user_id is None
        else query.filter(McpMarketInstallation.owner_user_id == owner_user_id)
    )
    return {str(row[0]) for row in query.all()}


def item_dict(
    db: Session,
    item: McpMarketItem,
    version: McpMarketVersion,
    *,
    installed: bool = False,
    system_provided: bool = False,
) -> Dict[str, Any]:
    auth_schema = list(version.auth_schema or [])
    auth_config = mcp_validation.normalize_auth_config(version.auth_config, auth_schema)
    requires_auth = any(method["type"] != "none" for method in auth_config["methods"])
    credentials_managed_by_admin = bool(
        mcp_credentials.admin_managed_credential_headers(
            db,
            item,
            version,
            auth_method=str(auth_config["default_method"]),
        )
    )
    if auth_config["credential_mode"] == "auto":
        auth_config["credential_mode"] = "admin" if credentials_managed_by_admin else "installer"
    auth_config = mcp_oauth_clients.present_oauth_methods(db, item.slug, auth_config)
    supports_admin_credentials = bool(mcp_credentials.admin_credential_source(db, item, version))
    return {
        "slug": item.slug,
        "display_name": item.display_name,
        "description": item.description or "",
        "summary": item.description or "",
        "user_intro": item.user_intro or "",
        "category": item.category,
        "tags": list(item.tags or []),
        "icon": item.icon or "",
        "publisher_name": item.publisher_name or "",
        "source": item.source,
        "version": version.version,
        "version_id": version.version_id,
        "transport": version.transport,
        # An owned item points at an internal platform process; its address is not for display.
        "url_origin": "" if managed_items.managed_by(version) else mcp_validation.safe_origin(version.url),
        "managed_by": managed_items.managed_by(version),
        "auth_schema": auth_schema,
        "auth_config": auth_config,
        "requires_auth": requires_auth,
        "credentials_managed_by_admin": credentials_managed_by_admin,
        "supports_admin_credentials": supports_admin_credentials,
        # Curated templates are re-seeded from code; only their shared OAuth App is editable.
        "curated": version.approved_by == "system-curated",
        "requires_user_credentials": requires_auth and not credentials_managed_by_admin,
        "tools": list(version.tools_json or []),
        "tool_count": len(version.tools_json or []),
        "tool_hash": version.tool_hash,
        "listing_notice": dict(version.listing_notice or {}),
        "status": item.status,
        "status_reason": item.status_reason or "",
        "last_verified_at": item.last_verified_at.isoformat() if item.last_verified_at else None,
        "installed": installed,
        # An enabled system copy already serves every user.
        "system_provided": system_provided,
        "deletable": True,
        "created_at": item.created_at.isoformat() if item.created_at else None,
        "updated_at": item.updated_at.isoformat() if item.updated_at else None,
    }


def list_market_items(
    db: Session,
    *,
    owner_user_id: Optional[str],
    viewer_user_id: Optional[str],
    include_disabled: bool = False,
    summary: bool = False,
    include_org: bool = False,
) -> Dict[str, Any]:
    """List market items. ``summary`` drops the fields only the detail view shows
    (tool schemas and the long introduction) to keep the list payload small.
    ``include_org`` adds the organization connectors that have no market item
    (user side; see ``mcp_org``)."""
    query = db.query(McpMarketItem).filter(McpMarketItem.deleted_at.is_(None))
    if not include_disabled:
        query = query.filter(McpMarketItem.status == "active")
    rows = query.order_by(McpMarketItem.updated_at.desc(), McpMarketItem.slug).all()
    installed = installed_slug_set(db, owner_user_id)
    system_provided = mcp_copies.system_server_ids(db)
    # One query for every latest version instead of one per item
    version_ids = [row.latest_version_id for row in rows if row.latest_version_id]
    versions = {
        v.version_id: v
        for v in (
            db.query(McpMarketVersion).filter(McpMarketVersion.version_id.in_(version_ids)).all()
            if version_ids
            else []
        )
    }
    items = [
        item_dict(
            db,
            row,
            versions.get(row.latest_version_id) or mcp_versions.version_for_item(db, row),
            installed=row.slug in installed,
            system_provided=row.slug in system_provided,
        )
        for row in rows
    ]
    if include_org:
        items.extend(mcp_org.list_org_items(db, viewer_user_id))
    if summary:
        for item in items:
            # The detail endpoint returns these; the list and install flow do not read them.
            for key in _DETAIL_ONLY_FIELDS:
                item.pop(key, None)
            item["user_intro"] = ""
    items = ml.annotate_and_filter(
        db,
        KIND_MCP,
        items,
        id_key="slug",
        include_disabled=include_disabled,
        viewer_user_id=viewer_user_id,
    )
    categories = [
        category
        for category in MCP_MARKET_CATEGORIES
        if any(i["category"] == category for i in items)
    ]
    return {"items": items, "categories": categories}


def get_market_item(
    db: Session,
    slug: str,
    *,
    owner_user_id: Optional[str],
    viewer_user_id: Optional[str],
    admin: bool = False,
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
            db,
            item,
            mcp_versions.version_for_item(db, item),
            installed=slug in installed_slug_set(db, owner_user_id),
            system_provided=slug in mcp_copies.system_server_ids(db),
        )
    state = ml.annotate_and_filter(
        db,
        KIND_MCP,
        [data],
        id_key="slug",
        include_disabled=admin,
        viewer_user_id=viewer_user_id,
    )
    if not state:
        raise ResourceNotFoundError("mcp_market_item", slug)
    return state[0]
