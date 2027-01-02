"""Catalog management API routes (v1)."""

import logging
from typing import Any, Dict, List

from api.catalog_listing import build_catalog
from core.foundation.auth.backend import UserContext, get_current_user
from core.capabilities.catalog.resolver import invalidate_capability_cache
from core.foundation.config.settings import settings
from core.foundation.db.threads import run_in_session
from core.foundation.infra.responses import success_response
from features.knowledge.edition import get_collections_async, is_enabled
from fastapi import APIRouter, Depends

router = APIRouter(prefix="/v1/catalog", tags=["Catalog"])
logger = logging.getLogger(__name__)


@router.get("", summary="获取能力目录")
async def get_catalog_items(
    user: UserContext = Depends(get_current_user),
):
    """获取完整能力目录，含技能（skills）、子智能体（agents）、MCP 服务及知识库（KB）。

    在系统默认配置的基础上叠加当前用户的个性化覆盖：每项的启用状态与配置优先返回
    用户自定义值，否则用默认值；管理员在 catalog.json 中禁用的项对前台完全隐藏。
    EE 的 KB 包含公共库与当前用户的私有库；CE 只返回当前用户的私有库。
    """
    external_items = await _external_collections()
    # The agent side caches capability resolution in-process for 30s, and the MCP container that
    # installs or deletes a skill cannot reach that cache. The frontend re-fetches this endpoint
    # after such a change, so clear it here: the skill then takes effect on the very next message.
    try:
        invalidate_capability_cache(str(user.user_id))
    except Exception as exc:  # noqa: BLE001
        logger.debug("catalog GET: invalidate_capability_cache failed: %s", exc)
    data = await run_in_session(build_catalog, user.user_id, external_items)
    return success_response(data=data, message="Catalog retrieved successfully")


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
