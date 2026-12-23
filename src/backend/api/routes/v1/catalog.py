"""Catalog management API routes (v1)."""

import logging
from typing import Any, Dict, List

from core.auth.backend import UserContext, get_current_user
from core.capabilities.catalog.runtime import get_runtime_catalog
from core.config.settings import settings
from core.db.threads import run_in_session
from features.knowledge.repository import KBRepository
from core.infra.responses import success_response
from features.knowledge.edition import get_collections_async, is_enabled
from core.capabilities.catalog.overrides import CatalogService, market_installed
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

router = APIRouter(prefix="/v1/catalog", tags=["Catalog"])
logger = logging.getLogger(__name__)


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


from features.marketplace.api.catalog_ownership import (
    _load_owned_capability_items,
    _plugin_component_ids,
)


def _local_kb_item(space, extra: Dict[str, Any], *, pinned: bool, **rights) -> Dict[str, Any]:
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
    }


def _get_catalog_items_sync(
    user: UserContext, db: Session, external_items: List[Dict[str, Any]]
):
    """获取完整能力目录，含技能（skills）、子智能体（agents）、MCP 服务及知识库（KB）。

    在系统默认配置的基础上叠加当前用户的个性化覆盖：每项的启用状态与配置优先返回
    用户自定义值，否则用默认值；管理员在 catalog.json 中禁用的项对前台完全隐藏。
    EE 的 KB 包含公共库与当前用户的私有库；CE 只返回当前用户的私有库。
    """
    # The agent side caches capability resolution in-process for 30s, and the MCP container that
    # installs or deletes a skill cannot reach that cache. The frontend re-fetches this endpoint
    # after such a change, so clear it here: the skill then takes effect on the very next message.
    try:
        from core.capabilities.catalog.resolver import invalidate_capability_cache

        invalidate_capability_cache(str(user.user_id))
    except Exception as exc:  # noqa: BLE001
        logger.debug("catalog GET: invalidate_capability_cache failed: %s", exc)

    # Static catalog.json + public DB-managed capabilities.
    base_catalog = get_runtime_catalog(db)

    try:
        user_overrides = CatalogService(db).get_user_overrides(user.user_id)
    except Exception as exc:
        logger.warning("Failed to load user catalog overrides: %s", exc)
        user_overrides = {"skills": [], "agents": [], "mcps": []}

    def merge_items(
        base_items: List[Dict], override_items: List[Dict], *, market_unlock: bool = False
    ) -> List[Dict]:
        """Merge base catalog items with user overrides.

        Admin lock rule: if an item is disabled in the base catalog
        (catalog.json enabled=false), user overrides cannot re-enable it —
        except, with ``market_unlock`` (connectors), a market install.
        """
        override_map = {item["id"]: item for item in override_items}

        result = []
        for base_item in base_items:
            item_id = base_item.get("id")
            base_enabled = bool(base_item.get("enabled", True))

            if not base_enabled and not (market_unlock and market_installed(override_map.get(item_id))):
                continue

            merged = dict(base_item)

            if item_id in override_map:
                override = override_map[item_id]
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

    # ── Private skills / MCPs self-added by the current user (owner-isolated, not in the global catalog) ──
    owned_skill_items, owned_mcp_items = _load_owned_capability_items(db, user.user_id)

    # A private install later promoted to global by an admin has the same entry_name but another id
    # (private id=entry-fingerprint, global id=entry): hide the private duplicate, comparing by
    # entry_name against enabled global items only.
    from core.capabilities.skills.installation import base_entry_name

    for kind, owned in (("skills", owned_skill_items), ("mcp", owned_mcp_items)):
        global_ids = {it.get("id") for it in base_catalog.get(kind, []) if it.get("enabled", True)}
        owned[:] = [it for it in owned if base_entry_name(it["id"], user.user_id) not in global_ids]

    mcp_items = merge_items(
        base_catalog.get("mcp", []) + owned_mcp_items, user_overrides.get("mcps", []), market_unlock=True
    )

    is_ce = settings.edition.edition == "ce"

    # ── Externally managed public knowledge collections ───────────────────────
    public_kb_items: List[Dict[str, Any]] = []
    if not is_ce and external_items:
        try:
            # Permission assignment: narrow to datasets visible to the current user (public + granted scoped; defaults to public when unset).
            from features.knowledge.edition import get_dataset_levels

            ds_ids = [str(item.get("id", "")).strip() for item in external_items if item.get("id")]
            ds_levels = get_dataset_levels(db, user.user_id, ds_ids)
            for item in external_items:
                ds_id = str(item.get("id", "")).strip()
                level = ds_levels.get(ds_id)
                if not level:
                    continue
                item["visibility"] = "public"
                item["is_public"] = True
                item["access_level"] = level
                public_kb_items.append(item)
        except Exception as exc:
            logger.warning("Failed to load external knowledge collections: %s", exc)

    # ── Private KB (local Milvus) ─────────────────────────────────────────────
    try:
        spaces = KBRepository(db).list_spaces(user.user_id)
    except Exception as exc:
        logger.warning("Failed to load private KB spaces: %s", exc)
        spaces = []
    private_kb_items: List[Dict[str, Any]] = []
    for space in spaces:
        if is_ce and space.visibility != "private":
            continue
        extra = space.extra_data if isinstance(space.extra_data, dict) else {}
        if extra.get("system_managed"):
            continue
        private_kb_items.append(
            _local_kb_item(
                space,
                extra,
                pinned=bool(extra.get("pinned")),
                editable=extra.get("editable", True) is not False,
                deletable=extra.get("deletable", True) is not False,
                uploadable=extra.get("uploadable", True) is not False,
            )
        )
    private_kb_items.sort(key=lambda item: (not bool(item.get("pinned")), item.get("name", "")))

    # ── Shared KB (admin-managed local Milvus: public = everyone / scoped = specified visibility) ──
    # Only shared spaces this user may access, minus the ones they own (already in private_kb_items);
    # capability bits follow the grant level. retrieve_local_kb admits the same visible set.
    public_local_kb_items: List[Dict[str, Any]] = []
    if not is_ce:
        try:
            from features.knowledge.edition import get_accessible_local_kb_levels, level_to_caps
            from features.knowledge.models import KBSpace

            levels = get_accessible_local_kb_levels(db, user.user_id)
            owned_ids = {s.kb_id for s in spaces}
            shared_ids = [kid for kid in levels if kid not in owned_ids]
            shared_spaces = (
                db.query(KBSpace)
                .filter(KBSpace.kb_id.in_(shared_ids), KBSpace.deleted_at.is_(None))
                .all()
                if shared_ids
                else []
            )
            for space in shared_spaces:
                extra = space.extra_data if isinstance(space.extra_data, dict) else {}
                if extra.get("system_managed"):
                    continue
                level = levels.get(space.kb_id, "view")
                public_local_kb_items.append(
                    _local_kb_item(
                        space, extra, pinned=False, access_level=level, **level_to_caps(level)
                    )
                )
        except Exception as exc:
            logger.warning("Failed to load shared KB spaces: %s", exc)
    public_local_kb_items.sort(key=lambda item: item.get("name", ""))

    # 显式标注来源，别让前端靠 kb_id 前缀猜。前缀是存储细节，不该成为跨端契约；
    # 能力位（capabilities.wiki 等）缺省视为「不具备」，而不是按来源反推。
    for item in public_kb_items:
        item.setdefault("source", "external")
        item.setdefault("capabilities", {})
    for item in public_local_kb_items + private_kb_items:
        item["source"] = "local"

    kb_items: List[Dict[str, Any]] = public_kb_items + public_local_kb_items + private_kb_items

    # 桌面双端的本机后端：云端账号的技能与连接器同步在本机登记表里，业务库中没有
    # 对应行。不在这里叠加进来，能力中心就只剩本机自带的内置项——显示的和真正生效的
    # 不是同一份。云端部署下叠加层为空，这几行是恒等变换。
    from features.desktop.capabilities import device_catalog

    overlay = device_catalog.catalog_overlay(user_id=str(user.user_id))
    skill_list = device_catalog.merge_items(
        merge_items(
            base_catalog.get("skills", []) + owned_skill_items, user_overrides.get("skills", [])
        ),
        overlay["skills"],
    )
    mcp_list = device_catalog.merge_items(mcp_items, overlay["mcp"])

    # 插件组件只在「插件」里展示，从技能 / 工具库列表剔除（不影响启用解析）。
    # 三个来源合起来才完整：业务库里的归属、内置插件包扫描、以及本机登记表里云端
    # 同步来的那部分。剔除放在叠加之后，两边的条目走同一道口径。
    plugin_skill_ids, plugin_mcp_ids = _plugin_component_ids(db)
    plugin_skill_ids |= overlay["hidden_skills"]
    plugin_mcp_ids |= overlay["hidden_mcp"]
    skill_list = [it for it in skill_list if it.get("id") not in plugin_skill_ids]
    mcp_list = [it for it in mcp_list if it.get("id") not in plugin_mcp_ids]

    data = {
        "skills": skill_list,
        "agents": merge_items(base_catalog.get("agents", []), user_overrides.get("agents", [])),
        "mcp": mcp_list,
        "kb": kb_items,
    }

    return success_response(data=data, message="Catalog retrieved successfully")


@router.get("", summary="获取能力目录")
async def get_catalog_items(
    user: UserContext = Depends(get_current_user),
):
    """Build the synchronous catalog outside the Uvicorn event loop."""
    external_items = await _external_collections()
    return await run_in_session(lambda db: _get_catalog_items_sync(user, db, external_items))


async def _external_collections() -> List[Dict[str, Any]]:
    """Shared directory read: memory when cached, a joined async wait only when cold."""
    if settings.edition.edition == "ce" or not is_enabled():
        return []
    try:
        return await get_collections_async()
    except Exception as exc:  # noqa: BLE001 - the catalog still lists local items
        logger.warning("Failed to load external knowledge collections: %s", exc)
        return []


from .catalog_mutations import router as mutations_router
router.include_router(mutations_router)
