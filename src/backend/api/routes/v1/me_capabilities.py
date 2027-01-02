"""Capability center — self-service addition of MCP tools / skills by users."""

from __future__ import annotations

import logging
from typing import Dict, List, Optional

from core.foundation.auth.backend import UserContext, get_current_user
from core.foundation.auth.capabilities import can_manage_owned, resolve_user_capabilities
from core.foundation.auth.constants import OWN_FLAG
from core.capabilities.mcp import private_servers
from core.capabilities.mcp.oauth import install_flow as mcp_oauth
from core.capabilities.mcp.oauth import client_identity
from core.capabilities.mcp.cache_refresh import refresh_mcp_caches
from core.capabilities.mcp.probe import probe_mcp_connectivity
from core.capabilities.mcp.network import validate_remote_mcp_url
from core.capabilities.skills.cache_refresh import refresh_after_commit
from core.capabilities.skills.management import (
    build_skill_content, extract_instructions, extract_mcp_server_ids,
    parse_and_upsert_skill_zip, resolve_mcp_bindings, resolve_ontology_workflows,
)
from core.capabilities.skills.store import write as skill_store
from core.foundation.config.settings import settings
from core.foundation.db.engine import get_db
from core.foundation.db.models import AdminMcpServer, AdminSkill
from core.foundation.db.threads import run_in_session
from core.foundation.harness.registry.run_capabilities import has_run_capabilities
from core.foundation.infra.exceptions import AccessDeniedError, BadRequestError, ResourceNotFoundError
from core.foundation.infra.responses import created_response, success_response
from fastapi import APIRouter, Depends, File, Request, UploadFile
from features.desktop.local.skills import editor as local_editor
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

router = APIRouter(prefix="/v1/me", tags=["My Capabilities"])
logger = logging.getLogger(__name__)

USER_SKILL_MAX_BYTES = 200 * 1024 * 1024
USER_SKILL_FILE_MAX_BYTES = 10 * 1024 * 1024


def _require_flag(user_id: str, db: Session, flag: str, label: str) -> None:
    if not resolve_user_capabilities(db, user_id).get(flag, False):
        raise AccessDeniedError(message=f"管理员未开放{label}功能", reason=f"{flag}_disabled")


def _require_own_or_market(user_id: str, db: Session, kind: str) -> None:
    if not can_manage_owned(resolve_user_capabilities(db, user_id), kind):
        label = "自助添加技能" if kind == "skill" else "自助添加 MCP"
        raise AccessDeniedError(message=f"管理员未开放{label}功能", reason=f"{OWN_FLAG[kind]}_disabled")


async def _validate_my_mcp_url(user_id: str, url: str) -> None:
    await run_in_session(lambda db: _require_flag(user_id, db, "can_add_mcp", "自助添加 MCP"))
    if not url.strip():
        raise BadRequestError(message="url 不能为空")
    await validate_remote_mcp_url(
        url, allow_private_network=settings.server.mcp_self_service_allow_private_network, require_https=False,
    )


def _get_own_skill(db: Session, user_id: str, skill_id: str) -> AdminSkill:
    row = db.query(AdminSkill).filter(AdminSkill.skill_id == skill_id, AdminSkill.owner_user_id == user_id).first()
    if not row:
        raise ResourceNotFoundError("skill", skill_id)
    return row


class CreateUserMcpRequest(BaseModel):
    display_name: str = Field(..., min_length=1, max_length=255, description="展示名称")
    description: str = Field("", max_length=2000)
    user_intro: Optional[str] = Field(None, description="能力中心详情页介绍（Markdown）")
    transport: str = Field("streamable_http", pattern=r"^(streamable_http|sse)$", description="仅支持远程 HTTP/SSE")
    url: str = Field(..., description="远程 MCP 端点 URL")
    headers: Dict[str, str] = Field(default_factory=dict, description="自定义请求头（如鉴权）")
    icon: Optional[str] = None


class StartUserMcpOAuthRequest(CreateUserMcpRequest):
    scopes: List[str] = Field(default_factory=list, max_length=50)
    client_id: str = Field("", max_length=512)
    client_secret: str = Field("", max_length=2000)


@router.post("/mcp-servers", status_code=201, summary="自助添加私有 MCP")
async def create_my_mcp_server(body: CreateUserMcpRequest, user: UserContext = Depends(get_current_user)):
    uid = str(user.user_id)
    await _validate_my_mcp_url(uid, body.url)
    row = private_servers.build_private_server(
        owner_user_id=uid, display_name=body.display_name, description=body.description,
        user_intro=body.user_intro, transport=body.transport, url=body.url,
        headers=body.headers or {}, icon=body.icon,
    )
    ok, err = await probe_mcp_connectivity(row, validate=True)
    if not ok:
        raise BadRequestError(message=f"MCP 连接失败，无法添加：{err}")
    return created_response(data=await private_servers.save_private_server(row, body.headers or {}))


@router.post("/mcp-servers/oauth/start", summary="通过浏览器 OAuth 授权添加私有 MCP")
async def start_my_mcp_oauth(
    body: StartUserMcpOAuthRequest, request: Request, user: UserContext = Depends(get_current_user),
):
    uid = str(user.user_id)
    await _validate_my_mcp_url(uid, body.url)
    return success_response(data=await mcp_oauth.start_private_oauth(
        owner_user_id=uid,
        target={
            "display_name": body.display_name, "description": body.description,
            "user_intro": body.user_intro, "transport": body.transport, "url": body.url,
            "headers": dict(body.headers or {}), "icon": body.icon,
            "scopes": [s.strip() for s in body.scopes if s.strip()],
        },
        api_base=client_identity.public_api_base(request),
        client_id=body.client_id, client_secret=body.client_secret,
    ))


@router.delete("/mcp-servers/{server_id}", summary="删除我的私有 MCP")
def delete_my_mcp_server(
    server_id: str, user: UserContext = Depends(get_current_user), db: Session = Depends(get_db),
):
    uid = str(user.user_id)
    _require_own_or_market(uid, db, "mcp")
    row = db.query(AdminMcpServer).filter(
        AdminMcpServer.server_id == server_id, AdminMcpServer.owner_user_id == uid,
    ).first()
    if not row:
        raise ResourceNotFoundError("mcp_server", server_id)
    db.delete(row)
    db.commit()
    refresh_mcp_caches()
    return success_response(data={"server_id": server_id, "deleted": True})


class CreateUserSkillRequest(BaseModel):
    expected_revision: Optional[str] = None
    name: str = Field(..., pattern=r"^[a-z0-9_-]{1,63}$", description="技能 id（小写字母/数字/-/_）")
    display_name: str = Field(..., min_length=1, max_length=255, description="展示名称")
    description: str = Field(..., min_length=1, max_length=2000, description="一句话描述")
    instructions: str = Field(..., min_length=1, description="技能正文（SKILL.md 指令，Markdown）")
    tags: List[str] = Field(default_factory=list)
    mcp_server_ids: Optional[List[str]] = Field(default=None, description="绑定的 MCP 服务；省略时编辑操作保留原绑定")
    user_intro: Optional[str] = Field(None, description="能力中心详情页介绍（Markdown）")
    icon: Optional[str] = Field(None, description="图标：preset:<key> / URL / data-URI")

    @field_validator("description", "instructions")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        v = (v or "").strip()
        if not v:
            raise ValueError("不能为空")
        return v


class UserSkillIconRequest(BaseModel):
    icon: str = Field("", description="图标：preset:<key> / URL / data-URI；空串=恢复默认")


@router.post("/skills/upload", status_code=201, summary="自助上传私有技能")
def upload_my_skill(
    file: UploadFile = File(...), user: UserContext = Depends(get_current_user), db: Session = Depends(get_db),
):
    uid = str(user.user_id)
    if has_run_capabilities():
        return created_response(data=local_editor.install_archive(uid, file.file.read()))
    _require_flag(uid, db, "can_add_skill", "自助添加技能")
    if not file.filename or not file.filename.endswith(".zip"):
        raise BadRequestError(message="仅接受 .zip 技能包")
    data = file.file.read()
    if len(data) > USER_SKILL_MAX_BYTES:
        raise BadRequestError(message=f"技能包过大（上限 {USER_SKILL_MAX_BYTES // (1024 * 1024)}MB）")
    result = parse_and_upsert_skill_zip(db, data, owner_user_id=uid)
    result["owner"] = "self"
    return created_response(data=result)


@router.post("/skills", status_code=201, summary="自助手写新建技能")
def create_my_skill(
    body: CreateUserSkillRequest, user: UserContext = Depends(get_current_user), db: Session = Depends(get_db),
):
    uid = str(user.user_id)
    if has_run_capabilities():
        return created_response(data=local_editor.save(uid, body))
    _require_flag(uid, db, "can_add_skill", "自助添加技能")

    skill_id = body.name
    existing = skill_store.get_row(db, skill_id)
    skill_store.check_owner(existing, uid, rename_hint=True)

    version = (existing.version if existing else None) or "1.0.0"
    existing_mcp_ids = extract_mcp_server_ids(existing.skill_content if existing else "")
    _, existing_mcp_tools = resolve_mcp_bindings(db, existing_mcp_ids, owner_user_id=uid, strict=False)
    if body.mcp_server_ids is None:
        mcp_server_ids = existing_mcp_ids
        allowed_tools = list((existing.allowed_tools if existing else None) or [])
    else:
        mcp_server_ids, mcp_tool_names = resolve_mcp_bindings(db, body.mcp_server_ids, owner_user_id=uid)
        additional = [t for t in ((existing.allowed_tools if existing else None) or []) if t not in set(existing_mcp_tools)]
        allowed_tools = list(dict.fromkeys([*additional, *mcp_tool_names]))

    content = build_skill_content(
        skill_id=skill_id, display_name=body.display_name, description=body.description,
        version=version, tags=body.tags, allowed_tools=allowed_tools, instructions=body.instructions,
        mcp_server_ids=mcp_server_ids, ontology_workflows=resolve_ontology_workflows(db, body.tags),
    )
    from core.ontology.build_validator import ensure_ontology_build_valid

    ensure_ontology_build_valid(
        db, asset_type="skill", name=body.display_name or skill_id, description=body.description,
        instructions=body.instructions, tool_names=list(allowed_tools),
        mcp_server_ids=mcp_server_ids, ontology_tags=list(body.tags),
    )
    fields = {
        "skill_content": content, "display_name": body.display_name, "description": body.description,
        "user_intro": body.user_intro, "tags": body.tags, "allowed_tools": allowed_tools, "is_enabled": True,
    }
    if existing is None:
        fields["version"] = version
    skill_store.put(db, skill_id, owner=uid, fields=fields, check=False)
    db.commit()
    if body.icon is not None:
        from core.capabilities.skills.icons import set_skill_icon
        set_skill_icon(db, skill_id, body.icon)
    skill_store.changed()
    return created_response(data={
        "id": skill_id, "owner": "self", "mcp_server_ids": mcp_server_ids,
        "allowed_tools": allowed_tools, "message": "Skill created",
    })


@router.get("/skills/{skill_id}", summary="获取我的私有技能（用于编辑）")
def get_my_skill(skill_id: str, user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
    uid = str(user.user_id)
    if has_run_capabilities():
        return success_response(data=local_editor.detail(uid, skill_id))
    _require_flag(uid, db, "can_add_skill", "自助添加技能")
    row = _get_own_skill(db, uid, skill_id)

    from core.capabilities.skills.binary_files import is_binary_value
    from core.capabilities.skills.icons import get_skill_icon

    return success_response(data={
        "id": row.skill_id, "display_name": row.display_name or row.skill_id,
        "description": row.description or "", "instructions": extract_instructions(row.skill_content),
        "tags": list(row.tags or []), "mcp_server_ids": extract_mcp_server_ids(row.skill_content),
        "allowed_tools": list(row.allowed_tools or []), "user_intro": row.user_intro,
        "icon": get_skill_icon(db, row.skill_id), "owner": "self",
        "extra_files": [
            {"filename": fn, "size": len(str(c).encode("utf-8")), "is_binary": is_binary_value(c)}
            for fn, c in sorted((row.extra_files or {}).items())
        ],
    })


@router.delete("/skills/{skill_id}", summary="删除我的私有技能")
def delete_my_skill(skill_id: str, user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
    uid = str(user.user_id)
    if has_run_capabilities():
        return success_response(data=local_editor.uninstall(uid, skill_id))
    _require_own_or_market(uid, db, "skill")
    row = _get_own_skill(db, uid, skill_id)
    skill_store.delete(db, [row])
    db.commit()
    from core.capabilities.skills.icons import delete_skill_icon

    delete_skill_icon(db, skill_id)
    skill_store.changed(deleted=[skill_id])
    return success_response(data={"skill_id": skill_id, "deleted": True})


@router.put("/skills/{skill_id}/icon", summary="设置我的私有技能图标")
def set_my_skill_icon(
    skill_id: str, body: UserSkillIconRequest,
    user: UserContext = Depends(get_current_user), db: Session = Depends(get_db),
):
    uid = str(user.user_id)
    if has_run_capabilities():
        return success_response(data=local_editor.icon(uid, skill_id, body.icon))
    _require_own_or_market(uid, db, "skill")
    _get_own_skill(db, uid, skill_id)
    from core.capabilities.skills.icons import set_skill_icon

    icon = set_skill_icon(db, skill_id, body.icon)
    refresh_after_commit()
    return success_response(data={"id": skill_id, "icon": icon})


from .me_skill_files import router as skill_files_router

router.include_router(skill_files_router)
