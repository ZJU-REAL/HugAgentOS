from __future__ import annotations

import re
import uuid
from typing import Any, Dict, List, Optional

from core.capabilities.mcp.cache_refresh import refresh_mcp_caches
from core.capabilities.mcp.tool_metadata import tool_snapshot_hash
from core.foundation.db.models import AdminMcpServer
from core.foundation.infra.exceptions import BadRequestError, ResourceNotFoundError
from core.foundation.infra.time import utc_now
from features.marketplace import mcp_validation
from features.marketplace.models import McpMarketInstallation, McpMarketItem, McpMarketVersion
from sqlalchemy.orm import Session


def require_active_item(db: Session, slug: str) -> McpMarketItem:
    item = (
        db.query(McpMarketItem)
        .filter(McpMarketItem.slug == slug, McpMarketItem.deleted_at.is_(None))
        .first()
    )
    if not item:
        raise ResourceNotFoundError("mcp_market_item", slug)
    return item


def require_installable_item(db: Session, slug: str) -> McpMarketItem:
    item = require_active_item(db, slug)
    if item.status != "active":
        raise ResourceNotFoundError("mcp_market_item", slug)
    return item


def version_for_item(db: Session, item: McpMarketItem) -> McpMarketVersion:
    version = (
        db.query(McpMarketVersion)
        .filter(McpMarketVersion.version_id == item.latest_version_id)
        .first()
    )
    if not version:
        raise ResourceNotFoundError("mcp_market_version", item.latest_version_id)
    return version


def _version_taken(db: Session, slug: str, candidate: str) -> bool:
    return (
        db.query(McpMarketVersion.version_id)
        .filter(
            McpMarketVersion.slug == slug,
            McpMarketVersion.version == candidate,
        )
        .first()
        is not None
    )


def publish_snapshot(
    db: Session,
    *,
    slug: str,
    display_name: str,
    description: str,
    user_intro: Optional[str],
    category: str,
    tags: List[str],
    icon: Optional[str],
    publisher_id: Optional[str],
    publisher_name: str,
    source: str,
    version: str,
    transport: str,
    url: str,
    auth_schema: List[Dict[str, Any]],
    auth_config: Optional[Dict[str, Any]],
    tools: List[Dict[str, Any]],
    source_server_id: Optional[str],
    approved_by: Optional[str],
) -> McpMarketItem:
    if _version_taken(db, slug, version):
        raise BadRequestError(message=f"市场条目 {slug} 已存在版本 {version}，请提升版本号")
    now, version_id = utc_now(), f"mcpver_{uuid.uuid4().hex}"
    item = db.query(McpMarketItem).filter(McpMarketItem.slug == slug).first()
    is_new = item is None
    if is_new:
        item = McpMarketItem(slug=slug, source=source, created_at=now)
    item.deleted_at = item.status_reason = None
    item.display_name, item.description, item.user_intro = display_name, description, user_intro
    item.category = mcp_validation.validate_category(category)
    item.tags, item.icon = tags, icon
    item.publisher_id, item.publisher_name = publisher_id, publisher_name
    item.latest_version_id, item.status = version_id, "active"
    item.last_verified_at = item.updated_at = now
    if is_new:
        db.add(item)
        db.flush()
    db.add(
        McpMarketVersion(
            version_id=version_id,
            slug=slug,
            version=mcp_validation.normalize_version(version),
            transport=transport,
            url=url,
            auth_schema=auth_schema,
            auth_config=mcp_validation.normalize_auth_config(auth_config, auth_schema),
            tools_json=tools,
            tool_hash=tool_snapshot_hash(tools),
            source_server_id=source_server_id,
            approved_by=approved_by,
            approved_at=now,
            created_at=now,
        )
    )
    return item


def next_revalidated_version(db: Session, slug: str, current_version: str) -> str:
    semantic = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", current_version)
    if semantic:
        major, minor, patch = (int(v) for v in semantic.groups())
        while _version_taken(db, slug, candidate := f"{major}.{minor}.{patch + 1}"):
            patch += 1
        return candidate
    base = re.sub(r"[^0-9A-Za-z._+-]", "-", current_version).strip("-.") or "1.0.0"
    seq = 1
    while _version_taken(db, slug, candidate := f"{base[:32]}+recheck.{seq}"):
        seq += 1
    return candidate


def version_probe_candidate(item: McpMarketItem, version: McpMarketVersion) -> AdminMcpServer:
    return AdminMcpServer(
        server_id=f"market_revalidate_{uuid.uuid4().hex}",
        display_name=item.display_name,
        description=item.description or "",
        user_intro=item.user_intro,
        transport=version.transport,
        command=None,
        args=[],
        url=version.url,
        env_vars={},
        env_inherit=[],
        headers={},
        is_enabled=False,
        sort_order=0,
        extra_config={},
        tools_json=list(version.tools_json or []),
        icon=item.icon,
        owner_user_id=None,
        source_plugin=None,
        created_by="market-revalidation",
    )


def accept_revalidated_snapshot(
    db: Session,
    item: McpMarketItem,
    version: McpMarketVersion,
    tools: List[Dict[str, Any]],
) -> McpMarketVersion:
    publish_snapshot(
        db,
        slug=item.slug,
        display_name=item.display_name,
        description=item.description or "",
        user_intro=item.user_intro,
        category=item.category,
        tags=list(item.tags or []),
        icon=item.icon,
        publisher_id=item.publisher_id,
        publisher_name=item.publisher_name or "",
        source=item.source,
        version=next_revalidated_version(db, item.slug, version.version),
        transport=version.transport,
        url=version.url,
        auth_schema=list(version.auth_schema or []),
        auth_config=dict(version.auth_config or {}),
        tools=tools,
        source_server_id=version.source_server_id,
        approved_by="admin-revalidation",
    )
    db.flush()
    accepted = version_for_item(db, item)
    if version.source_server_id:
        db.query(McpMarketInstallation).filter(
            McpMarketInstallation.slug == item.slug,
            McpMarketInstallation.server_id == version.source_server_id,
            McpMarketInstallation.version_id == version.version_id,
        ).update(
            {
                McpMarketInstallation.version_id: accepted.version_id,
                McpMarketInstallation.updated_at: utc_now(),
            },
            synchronize_session=False,
        )
    db.commit()
    refresh_mcp_caches()
    return accepted
