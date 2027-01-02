"""The catalog every user shares: catalog.json plus the shared rows of the database.

Admin-created skills, marketplace/plugin skills, and admin MCP rows live in the
database and are merged here at read time; they must not be persisted back into
``catalog.json``. A user's own switches and private items are ``resolver.py``'s.
"""

from __future__ import annotations

import copy
import logging
from time import monotonic
from typing import Any, Dict, List

from core.capabilities.catalog.details import resolve_skill_detail
from core.capabilities.catalog.items import catalog_item, merge_items_by_id
from core.capabilities.catalog.loader import shared_catalog
from core.capabilities.mcp.builtin_specs import is_removed_builtin_mcp_server
from core.capabilities.mcp.configured_servers import mcp_owner
from core.capabilities.skills.icons import get_skill_icons
from core.foundation.config.edition import edition_mcp_icons
from core.foundation.config.user_intros import MCP_SERVER_USER_INTROS
from core.foundation.db import engine
from core.foundation.db.models import AdminMcpServer, AdminSkill
from core.foundation.db.revisions import capability_revision
from core.foundation.harness.constants import MCP_CHANGED
from core.foundation.harness.registry import device_catalog
from core.foundation.harness.registry.cache_invalidation import cache_invalidators
from sqlalchemy.orm import Session, defer

logger = logging.getLogger(__name__)


# Default MCP tool icons, with edition icons merged in; read by the catalog, the admin MCP API
# (api/routes/v1/admin_mcp_server_schema.py), the desktop catalog and the MCP market.
# Paths must match assets under src/frontend/public/home/mcp/; update in sync when adding/renaming icons.
DEFAULT_MCP_ICONS: Dict[str, str] = {
    "retrieve_dataset_content": "/home/mcp/knowledge.svg",
    "internet_search": "/home/mcp/internet.svg",
    "web_fetch": "/home/mcp/source.svg",
    **edition_mcp_icons(),
}
_OVERLAY_CACHE_TTL = 30.0
# {include_runtime_details: (expires at, revision, (skills, connectors))}
_overlay_cache: Dict[bool, tuple] = {}


def invalidate_runtime_catalog_cache() -> None:
    _overlay_cache.clear()


cache_invalidators().register(MCP_CHANGED, "runtime_catalog", invalidate_runtime_catalog_cache)


def _public_db_skill_items(db: Session, *, include_runtime_details: bool) -> List[Dict[str, Any]]:
    icons = get_skill_icons(db) if include_runtime_details else {}
    rows = (
        db.query(AdminSkill)
        # The catalog lists skills: attachments are never needed, the text only for details.
        .options(
            defer(AdminSkill.extra_files),
            *(() if include_runtime_details else (defer(AdminSkill.skill_content),)),
        )
        .filter(AdminSkill.owner_user_id.is_(None))
        .order_by(AdminSkill.skill_id)
        .all()
    )
    items: List[Dict[str, Any]] = []
    for row in rows:
        enabled = bool(row.is_enabled) and str(row.dep_status or "ready") == "ready"
        item = catalog_item(
            item_id=row.skill_id,
            kind="tool_bundle",
            name=row.display_name or row.skill_id,
            description=row.description or "",
            enabled=enabled,
            version=row.version or "1.0.0",
            config={"tags": row.tags or []},
        )
        item["created_at"] = row.created_at.isoformat() if row.created_at else None
        if include_runtime_details:
            if detail := resolve_skill_detail(row.user_intro, row.skill_content or ""):
                item["detail"] = detail
            if icon := icons.get(row.skill_id, ""):
                item["icon"] = icon
        items.append(item)
    return items


def _public_db_mcp_items(db: Session, *, include_runtime_details: bool) -> List[Dict[str, Any]]:
    rows = (
        db.query(AdminMcpServer)
        .filter(AdminMcpServer.owner_user_id.is_(None))
        .order_by(AdminMcpServer.sort_order, AdminMcpServer.server_id)
        .all()
    )
    items: List[Dict[str, Any]] = []
    for row in rows:
        if is_removed_builtin_mcp_server(row.server_id, source_plugin=row.source_plugin):
            continue
        item = catalog_item(
            item_id=row.server_id,
            kind="mcp_server",
            name=row.display_name or row.server_id,
            description=row.description or "",
            enabled=bool(row.is_enabled),
            config={"server": row.server_id},
            icon=row.icon or DEFAULT_MCP_ICONS.get(row.server_id, ""),
        )
        item["created_at"] = row.created_at.isoformat() if row.created_at else None
        # Feature that owns the row (e.g. "datasources"); clients key tool UI off it.
        if owner := mcp_owner(row.extra_config):
            item["managed_by"] = owner
        item["tools"] = [
            t["name"]
            for t in (row.tools_json or [])
            if isinstance(t, dict) and isinstance(t.get("name"), str)
        ]
        if include_runtime_details:
            if detail := row.user_intro or MCP_SERVER_USER_INTROS.get(row.server_id, ""):
                item["detail"] = detail
        items.append(item)
    return items


def _public_db_overlay(
    db: Session, *, include_runtime_details: bool
) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """``(skills, connectors)`` every user shares, cached: callers never modify them."""
    now = monotonic()
    revision = capability_revision.current_revision()
    cached = _overlay_cache.get(include_runtime_details)
    # Another worker's MCP or skill change shows here on the next lookup, not after the TTL.
    if cached is not None and now < cached[0] and cached[1] == revision:
        return cached[2]

    complete = True
    try:
        skills = _public_db_skill_items(db, include_runtime_details=include_runtime_details)
    except Exception as exc:  # noqa: BLE001
        logger.warning("runtime catalog DB skill overlay failed: %s", exc)
        skills, complete = [], False
    try:
        mcps = _public_db_mcp_items(db, include_runtime_details=include_runtime_details)
    except Exception as exc:  # noqa: BLE001
        logger.warning("runtime catalog DB MCP overlay failed: %s", exc)
        mcps, complete = [], False
    if complete:  # one failed query must not hide them for everybody
        _overlay_cache[include_runtime_details] = (
            now + _OVERLAY_CACHE_TTL,
            revision,
            (skills, mcps),
        )
    return skills, mcps


def shared_runtime_catalog(
    db: Session, *, include_runtime_details: bool
) -> Dict[str, List[Dict[str, Any]]]:
    """Static catalog plus public DB-managed capabilities, for readers that never modify it.

    A failed read of the database leaves the static catalog, so a DB hiccup does not make
    the whole capability panel unusable.
    """
    catalog = shared_catalog(include_runtime_details=include_runtime_details)
    if device_catalog.active():
        # 混合模式：能力一律以云端账号同步下来的那份为准。本机自带的内置技能 / 连接器
        # 在这里就整体清空，清单、装配、显式点选、开关校验——所有读这份目录的地方同时
        # 生效，不会出现"能力中心看不到、模型还调得到"。用户自建的私有条目不走这条路，
        # 由 resolver.py / 路由按 owner 单独取，不受影响。
        return {**catalog, "skills": [], "mcp": []}
    skills, mcps = _public_db_overlay(db, include_runtime_details=include_runtime_details)
    return {
        **catalog,
        "skills": merge_items_by_id(catalog["skills"], skills),
        "mcp": merge_items_by_id(catalog["mcp"], mcps),
    }


def get_runtime_catalog(
    db: Session, *, include_runtime_details: bool = True
) -> Dict[str, List[Dict[str, Any]]]:
    """``shared_runtime_catalog`` as a copy the caller may modify."""
    return copy.deepcopy(
        shared_runtime_catalog(db, include_runtime_details=include_runtime_details)
    )


def warmup_runtime_catalog_cache() -> None:
    """Warm the public DB capability overlay used by chat capability resolution."""
    with engine.SessionLocal() as db:
        shared_runtime_catalog(db, include_runtime_details=False)
