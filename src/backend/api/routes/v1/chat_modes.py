"""Chat modes API (public visible list, private user modes, official console modes)."""

from typing import Any, Dict, List, Optional

from api.deps import require_config
from core.chat.modes.policy import ModePolicy, policy_for
from core.chat.modes.service import ChatModeService
from core.foundation.auth.backend import UserContext, get_current_user
from core.foundation.db.engine import get_db
from core.foundation.db.models.chat_mode import ChatMode
from core.foundation.infra.logging import get_logger
from core.foundation.infra.responses import created_response, success_response
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

logger = get_logger(__name__)
router = APIRouter(prefix="/v1/chat-modes", tags=["ChatModes"])


def _require_manage_cap(db: Session, user_id: str) -> None:
    from core.foundation.auth.capabilities import resolve_user_capabilities

    if not resolve_user_capabilities(db, user_id).get("can_manage_chat_modes", False):
        raise HTTPException(status_code=403, detail="无自定义模式权限（can_manage_chat_modes）")


class ChatModeIn(BaseModel):
    name: Optional[str] = Field(None, description="模式名称", max_length=100)
    slug: Optional[str] = Field(None, description="模式标识；留空由名称派生", max_length=64)
    description: Optional[str] = Field(None, description="一句话说明它改了什么", max_length=500)
    enabled: Optional[bool] = None
    sort_order: Optional[int] = None
    tool_scope: Optional[str] = Field(None, description="all=不收窄 / restricted=只用下面列出的")
    mcp_server_ids: Optional[List[str]] = None
    skill_ids: Optional[List[str]] = None
    plugin_ids: Optional[List[str]] = None
    agent_ids: Optional[List[str]] = Field(None, description="这个模式下可入场的子智能体")
    manual_invoke_enabled: Optional[bool] = None
    code_exec_enabled: Optional[bool] = None
    max_iters: Optional[int] = None
    default_effort: Optional[str] = Field(None, description="fast / medium / high / max")
    effort_locked: Optional[bool] = None
    prompt_kind: Optional[str] = Field(None, max_length=64)
    prompt_text: Optional[str] = None


def _public_mode_to_dict(row: ChatMode) -> Dict[str, Any]:
    return {
        "slug": row.slug, "name": row.name, "description": row.description or "",
        "is_builtin": bool(row.is_builtin), "is_private": row.owner_user_id is not None,
        "default_effort": row.default_effort, "effort_locked": bool(row.effort_locked),
    }


def _mode_to_dict(row: ChatMode) -> Dict[str, Any]:
    return {
        "id": row.id, **_public_mode_to_dict(row),
        "enabled": bool(row.enabled), "sort_order": row.sort_order, "tool_scope": row.tool_scope,
        "mcp_server_ids": row.mcp_server_ids or [], "skill_ids": row.skill_ids or [],
        "plugin_ids": row.plugin_ids or [], "agent_ids": row.agent_ids or [],
        "manual_invoke_enabled": bool(row.manual_invoke_enabled),
        "code_exec_enabled": bool(getattr(row, "code_exec_enabled", False)),
        "max_iters": row.max_iters, "prompt_kind": row.prompt_kind, "prompt_text": row.prompt_text,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def _router_mode_dict() -> Dict[str, Any]:
    from core.chat.constants import SLUG_AUTO

    return {
        "slug": SLUG_AUTO, "name": "智能路由", "description": "每次提问自动识别意图，进入合适的模式",
        "is_builtin": True, "is_private": False, "default_effort": "fast", "effort_locked": False, "is_router": True,
    }


def _router_visible(db: Session, user_id: str) -> bool:
    from core.chat.modes.router import user_allowed
    from core.foundation.config.store.intent_router_options import intent_router_enabled

    if not intent_router_enabled():
        return False
    try:
        return user_allowed(db, user_id)
    except Exception:  # noqa: BLE001
        logger.warning("intent router capability lookup failed user=%s", user_id, exc_info=True)
        return False


def _mode_policy(db: Session, user_id: str) -> ModePolicy:
    try:
        return policy_for(db, user_id)
    except Exception:  # noqa: BLE001
        logger.warning("chat mode policy lookup failed user=%s", user_id, exc_info=True)
        return ModePolicy(default_slug="standard", can_switch=True)


@router.get("", summary="当前用户可用的模式（对话框模式位数据源）")
def list_modes(user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
    service = ChatModeService(db)
    service.ensure_builtins()
    modes = [_public_mode_to_dict(r) for r in service.list_for_user(user.user_id)]
    if _router_visible(db, str(user.user_id)):
        modes.insert(0, _router_mode_dict())
    policy = _mode_policy(db, str(user.user_id))
    return success_response(data={"modes": modes, "default_slug": policy.default_slug, "can_switch": policy.can_switch})


@router.get("/options/mine", summary="我建模式时可选的能力清单")
def my_capability_options(user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
    _require_manage_cap(db, user.user_id)
    return success_response(data=ChatModeService(db).available_capabilities(user.user_id))


@router.get("/options/official", summary="官方模式可选的能力清单（Config 台）")
def official_capability_options(_: None = Depends(require_config), db: Session = Depends(get_db)):
    return success_response(data=ChatModeService(db).available_capabilities(None))


@router.get("/mine", summary="我自建的私有模式")
def list_my_modes(user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
    _require_manage_cap(db, user.user_id)
    return success_response(data={"modes": [_mode_to_dict(r) for r in ChatModeService(db).list_owned(user.user_id)]})


@router.post("/mine", status_code=status.HTTP_201_CREATED, summary="新建私有模式")
def create_my_mode(body: ChatModeIn, user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
    _require_manage_cap(db, user.user_id)
    return created_response(data=_mode_to_dict(ChatModeService(db).create(body.model_dump(exclude_unset=True), owner_user_id=user.user_id)))


@router.put("/mine/{mode_id}", summary="修改私有模式")
def update_my_mode(mode_id: str, body: ChatModeIn, user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
    _require_manage_cap(db, user.user_id)
    return success_response(data=_mode_to_dict(ChatModeService(db).update(mode_id, body.model_dump(exclude_unset=True), owner_user_id=user.user_id)))


@router.delete("/mine/{mode_id}", summary="删除私有模式")
def delete_my_mode(mode_id: str, user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
    _require_manage_cap(db, user.user_id)
    ChatModeService(db).delete(mode_id, owner_user_id=user.user_id)
    return success_response(data={"deleted": mode_id})


@router.get("/assignable", summary="可指派为默认模式的官方模式（权限配置）")
def list_assignable_modes(_: None = Depends(require_config), db: Session = Depends(get_db)):
    service = ChatModeService(db)
    service.ensure_builtins()
    return success_response(data={"modes": [{"slug": r.slug, "name": r.name} for r in service.list_official() if r.enabled]})


@router.get("/official", summary="官方模式列表（Config 台）")
def list_official_modes(_: None = Depends(require_config), db: Session = Depends(get_db)):
    service = ChatModeService(db)
    service.ensure_builtins()
    return success_response(data={"modes": [_mode_to_dict(r) for r in service.list_official()]})


@router.post("/official", status_code=status.HTTP_201_CREATED, summary="新建官方模式")
def create_official_mode(body: ChatModeIn, _: None = Depends(require_config), db: Session = Depends(get_db)):
    return created_response(data=_mode_to_dict(ChatModeService(db).create(body.model_dump(exclude_unset=True), owner_user_id=None)))


@router.put("/official/{mode_id}", summary="修改官方模式")
def update_official_mode(mode_id: str, body: ChatModeIn, _: None = Depends(require_config), db: Session = Depends(get_db)):
    return success_response(data=_mode_to_dict(ChatModeService(db).update(mode_id, body.model_dump(exclude_unset=True), owner_user_id=None)))


@router.delete("/official/{mode_id}", summary="删除官方模式（内置的只能停用）")
def delete_official_mode(mode_id: str, _: None = Depends(require_config), db: Session = Depends(get_db)):
    ChatModeService(db).delete(mode_id, owner_user_id=None)
    return success_response(data={"deleted": mode_id})
