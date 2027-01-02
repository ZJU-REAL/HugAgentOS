"""Authenticated user preferences stored in user metadata."""
from typing import Literal, List, Optional
from fastapi import APIRouter, Depends, Path
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from core.foundation.auth.backend import UserContext, get_current_user
from core.foundation.config.constants import DEFAULT_CHAT_MODEL_ALIAS
from core.foundation.db.engine import get_db
from core.foundation.db.json_merge import merge_json
from core.foundation.db.models import UserShadow
from core.foundation.db.repository import CatalogRepository, UserRepository
from core.foundation.infra.exceptions import AccessDeniedError, ResourceNotFoundError
from core.foundation.infra.responses import success_response
from core.foundation.infra.time import utc_now
router = APIRouter(prefix="/v1", tags=["Users"])

class UserPreferences(BaseModel):
    """User preferences model."""

    sidebar_layout: Optional[Literal["classic", "modern"]] = None
    default_model: Optional[str] = Field(None, description="Default AI model")
    language: Optional[str] = Field(None, description="Preferred language")
    theme: Optional[str] = Field(None, description="UI theme: light, dark, auto")
    enabled_skills: Optional[List[str]] = Field(
        default=None, description="Enabled skill IDs"
    )
    enabled_mcps: Optional[List[str]] = Field(
        default=None, description="Enabled MCP server IDs"
    )


def _own_shadow(
    user_repo: UserRepository, user: UserContext, user_id: str, action: str
) -> UserShadow:
    if user_id != user.user_id:
        raise AccessDeniedError(
            message="Access denied", reason=f"Users can only {action} their own preferences"
        )
    user_shadow = user_repo.get_by_id(user_id)
    if not user_shadow:
        raise ResourceNotFoundError(resource_type="user", resource_id=user_id)
    return user_shadow


def _sync_overrides(db: Session, user_id: str, kind: str, enabled_ids: List[str]) -> None:
    """Enable exactly ``enabled_ids``: existing overrides outside the list are switched off."""
    catalog_repo = CatalogRepository(db)
    existing = catalog_repo.list_overrides(user_id, kind=kind)
    for item_id in enabled_ids:
        catalog_repo.upsert_override(user_id=user_id, kind=kind, item_id=item_id, enabled=True)
    for override in existing:
        if override.item_id not in enabled_ids:
            catalog_repo.upsert_override(
                user_id=user_id, kind=kind, item_id=override.item_id, enabled=False
            )


@router.get("/users/{user_id}/preferences", summary="获取用户偏好设置")
def get_user_preferences(
    user_id: str = Path(..., description="User ID"),
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """获取用户偏好设置（默认模型、语言、主题，及启用的技能/MCP 列表）。仅能访问本人偏好。"""
    user_shadow = _own_shadow(UserRepository(db), user, user_id, "access")
    preferences = (user_shadow.extra_data or {}).get("preferences", {})
    overrides = CatalogRepository(db).list_overrides(user_id)
    data = {
        "default_model": preferences.get("default_model", DEFAULT_CHAT_MODEL_ALIAS),
        "language": preferences.get("language", "zh-CN"),
        "theme": preferences.get("theme", "auto"),
        "sidebar_layout": "classic" if preferences.get("sidebar_layout") == "classic" else "modern",
        "enabled_skills": [o.item_id for o in overrides if o.kind == "skill" and o.enabled],
        "enabled_mcps": [o.item_id for o in overrides if o.kind == "mcp" and o.enabled],
    }
    return success_response(data=data, message="User preferences retrieved successfully")


@router.put("/users/{user_id}/preferences", summary="更新用户偏好设置")
def update_user_preferences(
    preferences: UserPreferences,
    user_id: str = Path(..., description="User ID"),
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """更新用户偏好设置，字段均可选、仅传的才更新。仅能更新本人偏好；enabled_skills/enabled_mcps 同步到 catalog_overrides 表。"""
    user_repo = UserRepository(db)
    _own_shadow(user_repo, user, user_id, "update")

    # Lock the user row before merging JSON preferences to preserve concurrent updates.
    user_shadow = db.query(UserShadow).filter(UserShadow.user_id == user_id).with_for_update().populate_existing().one()

    stored = dict((user_shadow.extra_data or {}).get("preferences") or {})
    for field in ("default_model", "language", "theme", "sidebar_layout"):
        value = getattr(preferences, field)
        if value is not None:
            stored[field] = value
    user_shadow.updated_at = utc_now()
    merge_json(db, UserShadow.extra_data, UserShadow.user_id == user_id, {"preferences": stored})
    db.commit()

    if preferences.enabled_skills is not None:
        _sync_overrides(db, user_id, "skill", preferences.enabled_skills)
    if preferences.enabled_mcps is not None:
        _sync_overrides(db, user_id, "mcp", preferences.enabled_mcps)

    return success_response(message="User preferences updated successfully")
