"""Capability catalog preference mutations."""
import re
from typing import Any, Dict, Optional
from core.foundation.auth.backend import UserContext, get_current_user
from core.capabilities.catalog.public_catalog import get_runtime_catalog
from core.foundation.db.engine import get_db
from core.foundation.harness.registry.device_catalog import local_plugin_configs
from core.foundation.infra.exceptions import BadRequestError
from core.foundation.infra.responses import success_response
from core.capabilities.catalog.overrides import CatalogService
from core.capabilities.constants import OVERRIDE_MARKET_INSTALLED
from fastapi import APIRouter, Depends, Path
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from starlette.convertors import Convertor, register_url_convertor
from features.marketplace.api.catalog_ownership import _is_owned_capability
router = APIRouter()

# URL kind segment -> catalog kind. The bare ``kb`` segment is deliberately absent:
# ``/v1/catalog/kb/**`` belongs to the knowledge-base router (rename, documents,
# chunks, wiki…), so knowledge-base toggles use the ``knowledge_bases`` spelling.
_KIND_MAP = {
    "skill": "skill",
    "skills": "skill",
    "agent": "agent",
    "agents": "agent",
    "mcp": "mcp",
    "mcp_server": "mcp",
    "mcp_servers": "mcp",
    "knowledge_base": "kb",
    "knowledge_bases": "kb",
}


class _CatalogKindConvertor(Convertor):
    """Match only the kinds this router owns, so a sibling router's literal path
    under ``/v1/catalog`` is never swallowed by the ``{kind}`` wildcard, whatever
    the registration order (guarded by tests/api/test_route_ownership.py)."""

    regex = "|".join(sorted(map(re.escape, _KIND_MAP), key=len, reverse=True))

    def convert(self, value: str) -> str:
        return value

    def to_string(self, value: str) -> str:
        return value


register_url_convertor("catalog_kind", _CatalogKindConvertor())

# Request/Response Models
class UpdateCatalogRequest(BaseModel):
    """Request model for updating catalog configuration."""

    enabled: Optional[bool] = Field(None, description="Enable/disable the item")
    config: Optional[Dict[str, Any]] = Field(None, description="Configuration overrides")


@router.patch("/{kind:catalog_kind}/{id}", summary="更新能力配置")
def update_catalog_item(
    kind: str = Path(..., description="Item kind: skills, agents, mcp, or knowledge_bases"),
    id: str = Path(..., description="Item ID"),
    request: UpdateCatalogRequest = ...,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """更新当前用户对某能力项的配置（启用状态 enabled 与配置覆盖 config）。

    覆盖按用户独立存储，不影响其他用户或系统级默认值。kind 取值：skills / agents /
    mcp / knowledge_bases（知识库仅运行时开关，不落库；`/v1/catalog/kb/**` 归知识库
    路由，这里不接）。管理员在目录层禁用的项不可被用户重新启用；技能或工具变更会失效
    系统提示词缓存。
    """
    normalized_kind = _KIND_MAP[kind]

    if request.enabled is None and request.config is None:
        raise BadRequestError(
            message="At least one field must be provided",
            data={"allowed_fields": ["enabled", "config"]},
        )

    # 云端同步来的技能 / 智能体登记在本机登记表里，业务库没有对应行，写目录覆盖
    # 不会生效也读不回来。启停就写它——读写同源，运行时解析读的也是这份。
    if request.enabled is not None and normalized_kind in ("skill", "agent"):
        from features.desktop.capabilities import device_catalog

        if device_catalog.set_enabled(normalized_kind, id, request.enabled, user_id=str(user.user_id)):
            return success_response(
                data={"kind": normalized_kind, "id": id, "enabled": request.enabled, "config": {}},
                message="Capability toggle saved on this device",
            )

    # 云端下发的连接器不在本机目录里，它是在目录解析之后按 mcp.json 的托管标志
    # 追加回来的——所以启停只有写进那里才作数，写目录覆盖不会生效。
    if normalized_kind == "mcp" and request.enabled is not None:
        from features.desktop.bridge.managed_connectors import set_managed_connector_enabled

        if set_managed_connector_enabled(id, request.enabled):
            return success_response(
                data={"kind": normalized_kind, "id": id, "enabled": request.enabled, "config": {}},
                message="Connector toggle saved on this device",
            )

    # KB toggles are not persisted in DB catalog_overrides (no kb enum in schema).
    # Frontend persists UI preference locally; backend accepts request for API uniformity.
    if normalized_kind == "kb":
        return success_response(
            data={
                "kind": normalized_kind,
                "id": id,
                "enabled": True if request.enabled is None else request.enabled,
                "config": request.config or {},
            },
            message="Knowledge base toggle accepted (runtime-only)",
        )

    base_catalog = get_runtime_catalog(db, include_runtime_details=False)
    kind_bucket = {"skill": "skills", "agent": "agents"}.get(normalized_kind, "mcp")
    base_item = next(
        (item for item in base_catalog.get(kind_bucket, []) if item.get("id") == id), None
    )
    # Private items (skill/mcp self-added by a user) are not in the global catalog, but their owner may still override enable/disable
    if base_item is None and not _is_owned_capability(db, user.user_id, normalized_kind, id) and not (
        # Connectors packaged in a plugin installed on this device have no database row.
        normalized_kind == "mcp" and id in local_plugin_configs(str(user.user_id), enabled_only=False)
    ):
        raise BadRequestError(
            message="Item not found in catalog",
            data={
                "kind": normalized_kind,
                "item_id": id,
                "hint": f"The item may not exist in the {kind_bucket} catalog",
            },
        )

    catalog_service = CatalogService(db)
    user_overrides = catalog_service.get_user_overrides(user.user_id, normalized_kind)

    current_enabled = (base_item or {}).get("enabled", True)
    current_config = (base_item or {}).get("config", {})

    # Admin lock: if disabled at the catalog level, user cannot re-enable
    if not current_enabled and request.enabled is True:
        raise BadRequestError(
            message="此功能已被管理员禁用，无法启用", data={"kind": normalized_kind, "item_id": id}
        )

    override_key = "mcps" if kind_bucket == "mcp" else kind_bucket
    for override_item in user_overrides.get(override_key, []):
        if override_item.get("id") == id:
            current_enabled = override_item.get("enabled", current_enabled)
            current_config = override_item.get("config", current_config)
            break

    new_enabled = request.enabled if request.enabled is not None else current_enabled
    new_config = current_config.copy()
    if request.config is not None:
        # Only a market install may record that mark (it lifts the admin lock).
        new_config.update(
            {k: v for k, v in request.config.items() if k != OVERRIDE_MARKET_INSTALLED}
        )

    catalog_service.update_override(
        user_id=user.user_id,
        kind=normalized_kind,
        item_id=id,
        enabled=new_enabled,
        config=new_config or None,
    )

    from core.capabilities.catalog.resolver import invalidate_after_override

    invalidate_after_override(str(user.user_id))

    return success_response(
        data={"kind": normalized_kind, "id": id, "enabled": new_enabled, "config": new_config},
        message="Catalog item updated successfully",
    )
