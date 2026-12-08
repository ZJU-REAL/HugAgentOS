"""Personal sub-agent API for the community edition."""

from __future__ import annotations
from core.db.models.agent import DEFAULT_AGENT_MAX_ITERS

import logging
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from core.auth.backend import UserContext, get_current_user
from core.auth.capabilities import require_capability
from core.db.engine import get_db
from core.infra.exceptions import BadRequestError
from core.infra.responses import error_response, success_response
from core.capabilities.agents.markdown import agent_filename, agent_to_markdown, parse_agents_upload
from core.capabilities.agents.base_constants import AGENT_DESCRIPTION_MAX_LENGTH
from core.capabilities.agents.edition import UserAgentService
from fastapi import APIRouter, Depends, File, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

router = APIRouter(prefix="/v1/agents", tags=["User Agents"])
logger = logging.getLogger(__name__)


def _require_can_add_agent(user_id: str, db: Session) -> None:
    require_capability(db, user_id, "can_add_agent", "管理员未开放自建子智能体功能")


class AgentCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    avatar: Optional[str] = None
    description: Optional[str] = Field("", max_length=AGENT_DESCRIPTION_MAX_LENGTH)
    system_prompt: str = ""
    welcome_message: Optional[str] = ""
    suggested_questions: Optional[List[str]] = Field(default_factory=list)
    mcp_server_ids: Optional[List[str]] = Field(default_factory=list)
    skill_ids: Optional[List[str]] = Field(default_factory=list)
    plugin_ids: Optional[List[str]] = Field(default_factory=list)
    kb_ids: Optional[List[str]] = Field(default_factory=list)
    model_provider_id: Optional[str] = None
    temperature: Optional[float] = None
    max_tokens: Optional[int] = None
    max_iters: Optional[int] = DEFAULT_AGENT_MAX_ITERS
    timeout: Optional[int] = 120
    extra_config: Optional[Dict[str, Any]] = Field(default_factory=dict)


class AgentUpdateRequest(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=255)
    avatar: Optional[str] = None
    description: Optional[str] = Field(None, max_length=AGENT_DESCRIPTION_MAX_LENGTH)
    system_prompt: Optional[str] = None
    welcome_message: Optional[str] = None
    suggested_questions: Optional[List[str]] = None
    mcp_server_ids: Optional[List[str]] = None
    skill_ids: Optional[List[str]] = None
    plugin_ids: Optional[List[str]] = None
    kb_ids: Optional[List[str]] = None
    model_provider_id: Optional[str] = None
    temperature: Optional[float] = None
    max_tokens: Optional[int] = None
    max_iters: Optional[int] = None
    timeout: Optional[int] = None
    is_enabled: Optional[bool] = None
    extra_config: Optional[Dict[str, Any]] = None


@router.get("", summary="列出当前用户可见的所有子智能体")
def list_agents(
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    # 本机后端：云端账号的智能体登记在本机登记表里，业务库没有对应行。
    from features.desktop.capabilities import device_catalog

    agents = device_catalog.merge_items(
        UserAgentService(db).list_for_user(user.user_id),
        device_catalog.agent_entries(),
        key="agent_id",
    )
    return success_response(data=agents)


@router.get("/available-resources", summary="可绑定到子智能体的资源列表")
def available_resources(
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    data = UserAgentService(db).list_available_resources(owner_user_id=str(user.user_id))
    return success_response(data=data)


_IMPORT_FIELDS = [
    "name",
    "avatar",
    "description",
    "system_prompt",
    "welcome_message",
    "suggested_questions",
    "mcp_server_ids",
    "skill_ids",
    "plugin_ids",
    "kb_ids",
    "model_provider_id",
    "temperature",
    "max_tokens",
    "max_iters",
    "timeout",
    "is_enabled",
    "extra_config",
]


@router.post("/import", summary="导入子智能体（markdown / zip）")
def import_agents(
    file: UploadFile = File(...),
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """从上传文件导入个人子智能体：单个 frontmatter markdown（.md）或批量 zip。

    文件格式与导出一致（frontmatter 写配置、正文即 system prompt），也兼容旧版
    JSON 数组文件。需 ``can_add_agent`` 权限。
    """
    _require_can_add_agent(str(user.user_id), db)
    raw = file.file.read()
    try:
        items = parse_agents_upload(file.filename or "", raw)
    except ValueError as exc:
        raise BadRequestError(str(exc))

    svc = UserAgentService(db)
    agents = []
    for item in items:
        data = {k: item[k] for k in _IMPORT_FIELDS if k in item}
        try:
            agents.append(
                svc.create(
                    user_id=user.user_id,
                    operator_name=user.username,
                    owner_type="user",
                    data=data,
                )
            )
        except ValueError as exc:
            return error_response(code=400, message=f"{item.get('name')}: {exc}", status_code=400)
    logger.info("user_agents_imported: user=%s created=%d", user.user_id, len(agents))
    return success_response(data={"created": len(agents), "agents": agents})


@router.get("/{agent_id}/export", summary="导出子智能体为 markdown")
def export_agent(
    agent_id: str,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """把单个子智能体导出为 frontmatter markdown 文件（正文即 system prompt），
    对齐 Claude Code / pi agent 一类 harness 的 subagent 文件格式，可直接重新导入。
    """
    from core.capabilities.agents.builtin import list_builtin_subagents

    agent = next(
        (
            item
            for item in list_builtin_subagents(include_prompt=True)
            if item["agent_id"] == agent_id
        ),
        None,
    )
    if agent is None:
        svc = UserAgentService(db)
        try:
            agent = svc.get_by_id(agent_id, user_id=user.user_id)
        except LookupError:
            return error_response(code=404, message="Agent not found", status_code=404)
        except PermissionError:
            return error_response(code=403, message="Access denied", status_code=403)

    text = agent_to_markdown(agent)
    fname = agent_filename(str(agent.get("name") or "agent"))
    return Response(
        content=text,
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": f"attachment; filename=\"agent.md\"; filename*=UTF-8''{quote(fname)}"
        },
    )


@router.get("/{agent_id}", summary="子智能体详情")
def get_agent(
    agent_id: str,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        agent = UserAgentService(db).get_by_id(agent_id, user_id=user.user_id)
    except LookupError:
        return error_response(code=404, message="Agent not found", status_code=404)
    except PermissionError:
        return error_response(code=403, message="Access denied", status_code=403)
    return success_response(data=agent)


class AgentToggleRequest(BaseModel):
    enabled: bool


@router.put("/{agent_id}/toggle", summary="切换当前用户的管理员子智能体状态")
def toggle_admin_agent_for_user(
    agent_id: str,
    body: AgentToggleRequest,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """按用户启用或停用管理员发布的子智能体，只影响当前用户自己。"""
    try:
        agent = UserAgentService(db).set_admin_agent_enabled_for_user(
            agent_id, str(user.user_id), body.enabled
        )
    except LookupError:
        return error_response(code=404, message="Agent not found", status_code=404)
    return success_response(data=agent)


@router.post("", summary="创建个人子智能体")
def create_agent(
    body: AgentCreateRequest,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_can_add_agent(str(user.user_id), db)
    try:
        agent = UserAgentService(db).create(
            user_id=user.user_id,
            operator_name=user.username,
            owner_type="user",
            data=body.model_dump(exclude_none=True),
        )
    except PermissionError as exc:
        return error_response(code=403, message=str(exc), status_code=403)
    except ValueError as exc:
        return error_response(code=400, message=str(exc), status_code=400)
    return success_response(data=agent)


@router.put("/{agent_id}", summary="更新个人子智能体")
def update_agent(
    agent_id: str,
    body: AgentUpdateRequest,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    data = body.model_dump(exclude_none=True)
    # 云端同步来的智能体登记在本机登记表里，本机业务库没有对应行——不先拦下来，
    # 卡片上的开关会打成 404。本机只允许改启停，定义仍以云端那份为准。
    from features.desktop.capabilities import device_catalog

    projected = device_catalog.toggle_projected_agent(agent_id, data)
    if projected is not None:
        return success_response(data=projected)

    from core.capabilities.agents.base import require_edit_permission

    require_edit_permission(db, user.user_id, data)

    try:
        agent = UserAgentService(db).update(
            agent_id,
            user_id=user.user_id,
            operator_name=user.username,
            owner_type="user",
            data=data,
        )
    except LookupError:
        return error_response(code=404, message="Agent not found", status_code=404)
    except PermissionError:
        return error_response(code=403, message="Access denied", status_code=403)
    return success_response(data=agent)


@router.delete("/{agent_id}", summary="删除个人子智能体")
def delete_agent(
    agent_id: str,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        UserAgentService(db).delete(agent_id, user_id=user.user_id, owner_type="user")
    except LookupError:
        return error_response(code=404, message="Agent not found", status_code=404)
    except PermissionError:
        return error_response(code=403, message="Access denied", status_code=403)
    return success_response(data={"deleted": True})


__all__ = ["AgentCreateRequest", "AgentUpdateRequest", "router"]
