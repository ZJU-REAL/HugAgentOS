"""The capability catalog one user sees: skills, agents, connectors and knowledge bases.

The catalog has several sources (catalog.json with its admin overrides, the user's own installs,
knowledge bases, the desktop overlay), some of them product features, so it is composed here
rather than in ``core``. Blocking database work: async callers run :func:`build_catalog` in a
worker thread.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Iterable, List

from core.capabilities.catalog.overrides import CatalogService, market_installed
from core.capabilities.catalog.public_catalog import get_runtime_catalog
from core.foundation.config.settings import settings
from features.knowledge.repository import KBRepository
from features.marketplace.api.catalog_ownership import (
    _load_owned_capability_items,
    _plugin_component_ids,
)
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

Item = Dict[str, Any]


def _index_modes_of(space) -> List[str]:
    """自建知识库的索引模式；解析失败按仅 RAG（历史库的语义）。"""
    try:
        from features.knowledge.wiki.config import index_modes_of

        return index_modes_of(space)
    except Exception:  # noqa: BLE001
        return ["rag"]


def _kb_capabilities(space) -> Dict[str, bool]:
    """索引模式 → 能力位，字段与外接知识库的 capabilities 同构。"""
    try:
        from features.knowledge.wiki_router import capabilities_for_local_kb

        return capabilities_for_local_kb(space)
    except Exception:  # noqa: BLE001
        return {"vector": True, "keyword": True, "wiki": False, "graph": False}


def _local_kb_item(space, extra: Item, *, pinned: bool, **rights) -> Item:
    # Only the admin-defined tag is shown; visibility grants are not exposed as labels.
    tag = str(extra.get("tag") or "").strip()
    return {
        "id": space.kb_id,
        "kind": "knowledge_base",
        "name": space.name,
        "description": space.description or "",
        "desc": space.description or "",
        "enabled": True,
        "version": "local",
        "provider": "HugAgentOS-KB",
        "visibility": space.visibility,
        "is_public": space.visibility == "public",
        "chunk_method": space.chunk_method or "semantic",
        "index_modes": _index_modes_of(space),
        # 前端据此决定是否渲染 Wiki / 图谱入口，与外接知识库的字段同构
        "capabilities": _kb_capabilities(space),
        "document_count": space.document_count or 0,
        "total_size_bytes": space.total_size_bytes or 0,
        "detail": f"### {space.name}\n\n{space.description or '暂无简介'}\n",
        "tags": [tag] if tag else [],
        "system_managed": False,
        "pinned": pinned,
        **rights,
        # 显式标注来源，别让前端靠 kb_id 前缀猜。前缀是存储细节，不该成为跨端契约；
        # 能力位（capabilities.wiki 等）缺省视为「不具备」，而不是按来源反推。
        "source": "local",
    }


def _merge_overrides(
    base_items: Iterable[Item], override_items: Iterable[Item], *, market_unlock: bool = False
) -> List[Item]:
    """Merge base catalog items with user overrides.

    Admin lock rule: if an item is disabled in the base catalog (catalog.json enabled=false),
    user overrides cannot re-enable it — except, with ``market_unlock`` (connectors), a market
    install.
    """
    override_map = {item["id"]: item for item in override_items}
    result = []
    for base_item in base_items:
        override = override_map.get(base_item.get("id"))
        if not base_item.get("enabled", True) and not (
            market_unlock and market_installed(override)
        ):
            continue

        merged = dict(base_item)
        if override is not None:
            merged["enabled"] = override["enabled"]
            if override.get("config"):
                merged["config"] = {**merged.get("config", {}), **override["config"]}

        config = merged.get("config", {})
        if isinstance(config, dict):
            tags = config.get("tags")
            if isinstance(tags, list):
                merged["tags"] = [str(tag).strip() for tag in tags if str(tag).strip()]
            server = config.get("server")
            if isinstance(server, str) and server.strip():
                merged["server"] = server.strip()
        result.append(merged)
    return result


def _user_overrides(db: Session, user_id: str) -> Dict[str, List[Item]]:
    try:
        return CatalogService(db).get_user_overrides(user_id)
    except Exception as exc:
        logger.warning("Failed to load user catalog overrides: %s", exc)
        return {}


def _owned_items(db: Session, user_id: str, base_catalog: Dict[str, List[Item]]) -> tuple:
    """Private skills / connectors the user added (owner-isolated, not in the global catalog).

    A private install later promoted to global by an admin has the same entry_name but another id
    (private id=entry-fingerprint, global id=entry): hide the private duplicate, comparing by
    entry_name against enabled global items only.
    """
    from core.capabilities.skills.installation import base_entry_name

    skills, connectors = _load_owned_capability_items(db, user_id)

    def visible(kind: str, owned: List[Item]) -> List[Item]:
        global_ids = {it.get("id") for it in base_catalog.get(kind, []) if it.get("enabled", True)}
        return [it for it in owned if base_entry_name(it["id"], user_id) not in global_ids]

    return visible("skills", skills), visible("mcp", connectors)


def _external_kb_items(db: Session, user_id: str, external_items: List[Item]) -> List[Item]:
    """Externally managed collections this user may see (public + granted; public when unset)."""
    items: List[Item] = []
    try:
        from features.knowledge.edition import get_dataset_levels

        ds_ids = [str(item.get("id", "")).strip() for item in external_items if item.get("id")]
        levels = get_dataset_levels(db, user_id, ds_ids)
        for item in external_items:
            level = levels.get(str(item.get("id", "")).strip())
            if not level:
                continue
            item.update(visibility="public", is_public=True, access_level=level)
            item.setdefault("source", "external")
            item.setdefault("capabilities", {})
            items.append(item)
    except Exception as exc:
        logger.warning("Failed to load external knowledge collections: %s", exc)
    return items


def _extra_of(space) -> Item:
    return space.extra_data if isinstance(space.extra_data, dict) else {}


def _private_kb_items(spaces: Iterable, *, private_only: bool) -> List[Item]:
    items = []
    for space in spaces:
        extra = _extra_of(space)
        if extra.get("system_managed") or (private_only and space.visibility != "private"):
            continue
        items.append(
            _local_kb_item(
                space,
                extra,
                pinned=bool(extra.get("pinned")),
                editable=extra.get("editable", True) is not False,
                deletable=extra.get("deletable", True) is not False,
                uploadable=extra.get("uploadable", True) is not False,
            )
        )
    return sorted(items, key=lambda item: (not item["pinned"], item["name"]))


def _shared_kb_items(db: Session, user_id: str, owned_ids: set) -> List[Item]:
    """Admin-managed knowledge bases shared with this user (public = everyone / scoped = granted).

    The ones the user owns are listed as private already; capability bits follow the grant level.
    retrieve_local_kb admits the same visible set.
    """
    items: List[Item] = []
    try:
        from features.knowledge.edition import get_accessible_local_kb_levels, level_to_caps
        from features.knowledge.models import KBSpace

        levels = get_accessible_local_kb_levels(db, user_id)
        shared_ids = [kb_id for kb_id in levels if kb_id not in owned_ids]
        shared = (
            db.query(KBSpace)
            .filter(KBSpace.kb_id.in_(shared_ids), KBSpace.deleted_at.is_(None))
            .all()
            if shared_ids
            else []
        )
        for space in shared:
            extra = _extra_of(space)
            if extra.get("system_managed"):
                continue
            level = levels.get(space.kb_id, "view")
            items.append(
                _local_kb_item(
                    space, extra, pinned=False, access_level=level, **level_to_caps(level)
                )
            )
    except Exception as exc:
        logger.warning("Failed to load shared KB spaces: %s", exc)
    return sorted(items, key=lambda item: item["name"])


def _knowledge_items(db: Session, user_id: str, external_items: List[Item]) -> List[Item]:
    """EE lists external, shared and private knowledge bases; CE only the user's private ones."""
    is_ce = settings.edition.edition == "ce"
    try:
        spaces = KBRepository(db).list_spaces(user_id)
    except Exception as exc:
        logger.warning("Failed to load private KB spaces: %s", exc)
        spaces = []
    private = _private_kb_items(spaces, private_only=is_ce)
    if is_ce:
        return private
    external = _external_kb_items(db, user_id, external_items) if external_items else []
    return external + _shared_kb_items(db, user_id, {s.kb_id for s in spaces}) + private


def build_catalog(db: Session, user_id: str, external_items: List[Item]) -> Dict[str, List[Item]]:
    """The full catalog with the user's own switches applied.

    Items an administrator disabled in catalog.json are left out entirely. ``external_items`` is
    the external knowledge directory, fetched by the async caller.
    """
    base_catalog = get_runtime_catalog(db)
    overrides = _user_overrides(db, user_id)
    owned_skills, owned_connectors = _owned_items(db, user_id, base_catalog)
    skills = _merge_overrides(
        base_catalog.get("skills", []) + owned_skills, overrides.get("skills", [])
    )
    connectors = _merge_overrides(
        base_catalog.get("mcp", []) + owned_connectors,
        overrides.get("mcps", []),
        market_unlock=True,
    )
    knowledge = _knowledge_items(db, user_id, external_items)

    # 桌面双端的本机后端：云端账号的技能与连接器同步在本机登记表里，业务库中没有
    # 对应行。不在这里叠加进来，能力中心就只剩本机自带的内置项——显示的和真正生效的
    # 不是同一份。云端部署下叠加层为空，这几行是恒等变换。
    from features.desktop.capabilities import device_catalog

    overlay = device_catalog.catalog_overlay(user_id=str(user_id))
    skills = device_catalog.merge_items(skills, overlay["skills"])
    connectors = device_catalog.merge_items(connectors, overlay["mcp"])

    # 插件组件只在「插件」里展示，从技能 / 工具库列表剔除（不影响启用解析）。
    # 三个来源合起来才完整：业务库里的归属、内置插件包扫描、以及本机登记表里云端
    # 同步来的那部分。剔除放在叠加之后，两边的条目走同一道口径。
    plugin_skills, plugin_connectors = _plugin_component_ids(db)
    hidden_skills = plugin_skills | overlay["hidden_skills"]
    hidden_connectors = plugin_connectors | overlay["hidden_mcp"]
    return {
        "skills": [it for it in skills if it.get("id") not in hidden_skills],
        "agents": _merge_overrides(base_catalog.get("agents", []), overrides.get("agents", [])),
        "mcp": [it for it in connectors if it.get("id") not in hidden_connectors],
        "kb": knowledge,
    }
