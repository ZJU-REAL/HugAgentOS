"""Memory management API (L1 profile, L2 procedures, L3 graph, settings, audit)."""

import os
from dataclasses import replace
from typing import Any, Dict, Optional

from core.foundation.auth.accounts.users import UserService
from core.foundation.auth.backend import UserContext, get_current_user
from core.foundation.config.settings import settings as _jx_settings
from core.foundation.db.engine import get_db
from core.foundation.db.threads import run_db, run_in_session
from core.foundation.infra.responses import error_response, success_response
from core.memory.access import authorized_memory_context
from core.memory.context import MemoryContext
from core.memory.graph.store import delete_graph_relation, list_graph_relations
from core.memory.profile.service import delete_field as profile_delete_field
from core.memory.profile.service import get as profile_get
from core.memory.settings import MemorySettingsService
from core.memory.vector.entries import delete_all_memories, delete_memory, get_all_memories
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

router = APIRouter(prefix="/v1/memories", tags=["memories"])


class MemorySettingsRequest(BaseModel):
    memory_enabled: bool | None = None
    memory_write_enabled: bool | None = None
    reranker_enabled: bool | None = None


class MemoryEditRequest(BaseModel):
    text: str = Field(..., min_length=1, description="记忆正文")
    message_id: Optional[str] = Field(None, description="上报该记忆的消息 id")
    operation_id: Optional[str] = Field(None, description="客户端生成的本次修改幂等键")


class ProfileFieldRequest(BaseModel):
    key: str = Field(..., min_length=1, description="档案字段键，如 identity.dept")
    text: str = Field(..., min_length=1, description="字段取值")
    workspace_id: str = "default"
    message_id: Optional[str] = None
    operation_id: Optional[str] = None


def _is_reranker_available() -> bool:
    try:
        from core.models.config import ModelConfigService

        cfg = ModelConfigService.get_instance().resolve("reranker")
        if cfg and cfg.base_url and cfg.model_name:
            return True
    except Exception:
        pass
    return bool(os.getenv("RERANKER_URL") and os.getenv("RERANKER_MODEL"))


async def _finish_outbox_edit(job_id: str, payload: Dict[str, Any]):
    from core.memory.outbox import consume_outbox_job, kick_outbox_drain

    outcome = await consume_outbox_job(job_id)
    if outcome["status"] == "quarantined":
        return error_response(code=50003, message="修改失败", status_code=500)
    if outcome["status"] != "succeeded":
        kick_outbox_drain()
        return success_response(data={**payload, "status": "queued", "job_id": job_id})
    return success_response(data={**payload, "status": "succeeded", "job_id": job_id})


async def _readable_message(message_id: Optional[str], user: UserContext) -> Optional[str]:
    """The message whose card a memory change may also update; ignored when it is not the caller's to see."""
    from core.evolution.settlement.settlement_store import readable_message_id

    return await run_db(readable_message_id, message_id, str(user.user_id)) if message_id else None


async def _finish_delete(ok: bool, handle: str, message_id: Optional[str], user: UserContext):
    if not ok:
        return error_response(code=50001, message="删除失败", status_code=500)
    if message_id := await _readable_message(message_id, user):
        from core.evolution.settlement.settlement_store import drop_entry

        await run_db(drop_entry, message_id, handle)
    return success_response(data={"deleted": handle})


@router.get("/settings", summary="获取记忆设置")
def get_memory_settings(
    user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)
):
    s = UserService(db).get_user_settings(str(user.user_id))
    return success_response(
        data={
            "memory_enabled": s.get("memory_enabled", False),
            "memory_write_enabled": s.get("memory_write_enabled", False),
            **MemorySettingsService(db).availability(),
            "reranker_enabled": s.get("reranker_enabled", False),
            "reranker_available": _is_reranker_available(),
        }
    )


@router.patch("/settings", summary="更新记忆设置")
def update_memory_settings(
    body: MemorySettingsRequest,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    patch = {k: v for k, v in body.model_dump().items() if v is not None}
    if patch.get("memory_enabled") is True or patch.get("memory_write_enabled") is True:
        from core.foundation.auth.capabilities import require_capability

        require_capability(
            db, str(user.user_id), "can_use_memory", "未开通记忆管理，无法开启长期记忆"
        )
    if patch:
        MemorySettingsService(db).validate_patch(patch)
        UserService(db).update_user_metadata(user_id=str(user.user_id), patch=patch)
    return success_response(data=patch)


def _graph_scope(db: Session, user_id: str, project_id: Optional[str]):
    if project_id:
        from core.foundation.auth.capabilities import user_has_capability
        from core.workspace.projects.edition import project_memory_policy

        if not user_has_capability(db, user_id, "can_use_memory"):
            return False, user_id
        return project_memory_policy(db, project_id, user_id) or (False, user_id)
    return bool(UserService(db).get_user_settings(user_id).get("memory_enabled", False)), user_id


def _list_scope(db: Session, user_id: str, project_id: Optional[str]):
    if project_id:
        from core.foundation.auth.edition import resolve_project_access
        from core.foundation.db.models import Project

        project = db.query(Project).filter_by(project_id=project_id, deleted_at=None).first()
        if project is None or resolve_project_access(db, user_id, project).level == "none":
            return None
    return _graph_scope(db, user_id, project_id)


def _flatten_fact_metadata(item: dict) -> dict:
    if not isinstance(item, dict):
        return item
    meta = item.get("metadata") or {}
    return {
        **item,
        "layer": meta.get("layer", "L2"),
        "source": meta.get("source"),
        "tags": meta.get("tags") or [],
        "confidentiality": meta.get("confidentiality"),
        "ttl_days": meta.get("ttl_days"),
        "evidence": meta.get("evidence"),
        "memory_type": meta.get("memory_type") or "",
        "why": meta.get("why") or "",
        "applies_to": meta.get("applies_to") or "",
        "strength": meta.get("strength") or "",
        "seen_count": meta.get("seen_count"),
        "expiration_date": meta.get("expiration_date"),
        "author_user_id": meta.get("author_user_id") or meta.get("user_id"),
    }


@router.get("", summary="查询长期记忆列表")
async def list_memories(
    project_id: Optional[str] = Query(
        None, description="若指定，只返回属于该项目 workspace 的记忆"
    ),
    user: UserContext = Depends(get_current_user),
):
    if not _jx_settings.memory.enabled:
        return success_response(data={"enabled": False, "items": [], "count": 0})
    scope = await run_in_session(_list_scope, str(user.user_id), project_id)
    if scope is None:
        return error_response(code=40401, message="项目不存在", status_code=404)
    ws_enabled, scope_user_id = scope
    if not ws_enabled:
        return success_response(data={"enabled": False, "items": [], "count": 0})

    if project_id:
        filtered = await get_all_memories(scope_user_id, workspace_id=f"project:{project_id}")
    else:
        raw_items = await get_all_memories(scope_user_id)
        filtered = [
            it
            for it in raw_items
            if ((it.get("metadata") or {}).get("workspace_id") or "default") == "default"
        ]
    items = [_flatten_fact_metadata(it) for it in filtered]
    return success_response(data={"enabled": True, "items": items, "count": len(items)})


@router.delete("", summary="清空全部记忆")
async def remove_all_memories(user: UserContext = Depends(get_current_user)):
    if not await delete_all_memories(str(user.user_id)):
        return error_response(code=50002, message="清空失败", status_code=500)
    return success_response(data={"message": "已清空所有记忆"})


@router.patch("/profile/field", summary="修改单条档案记忆")
async def edit_profile_field(
    body: ProfileFieldRequest, user: UserContext = Depends(get_current_user)
):
    from core.memory.outbox import enqueue_profile_edit_job

    ctx = MemoryContext(
        user_id=str(user.user_id),
        workspace_id=body.workspace_id,
        write_enabled=True,
        actor=str(user.user_id),
        message_id=await _readable_message(body.message_id, user),
    )
    job_id = await run_db(
        enqueue_profile_edit_job, ctx, body.key, body.text, operation_id=body.operation_id
    )
    return await _finish_outbox_edit(job_id, {"key": body.key, "text": body.text})


@router.delete("/profile/field", summary="删除单条档案记忆")
async def remove_profile_field(
    key: str = Query(..., description="档案字段键"),
    workspace_id: str = Query("default"),
    message_id: Optional[str] = Query(None),
    user: UserContext = Depends(get_current_user),
):
    ctx = MemoryContext(
        user_id=str(user.user_id),
        workspace_id=workspace_id,
        write_enabled=True,
        actor=str(user.user_id),
    )
    return await _finish_delete(await profile_delete_field(ctx, key), key, message_id, user)


@router.delete("/graph/{relation_id}", summary="删除单条图谱关系")
async def remove_graph_relation(
    relation_id: str,
    message_id: Optional[str] = Query(None, description="上报该关系的消息 id"),
    user: UserContext = Depends(get_current_user),
):
    deleted = await delete_graph_relation(relation_id, scope_user_id=str(user.user_id))
    return await _finish_delete(deleted, relation_id, message_id, user)


@router.patch("/{memory_id}", summary="修改单条记忆")
async def edit_memory(
    memory_id: str, body: MemoryEditRequest, user: UserContext = Depends(get_current_user)
):
    from core.memory.outbox import enqueue_memory_edit_job

    ctx = await authorized_memory_context(memory_id, str(user.user_id))
    if ctx is None:
        return error_response(code=40401, message="记忆不存在", status_code=404)
    ctx = replace(ctx, message_id=await _readable_message(body.message_id, user))
    job_id = await run_db(
        enqueue_memory_edit_job, ctx, memory_id, body.text, operation_id=body.operation_id
    )
    return await _finish_outbox_edit(job_id, {"id": memory_id, "text": body.text})


@router.delete("/{memory_id}", summary="删除单条记忆")
async def remove_memory(
    memory_id: str,
    message_id: Optional[str] = Query(None, description="上报该记忆的消息 id"),
    user: UserContext = Depends(get_current_user),
):
    if await authorized_memory_context(memory_id, str(user.user_id)) is None:
        return error_response(code=40401, message="记忆不存在", status_code=404)
    return await _finish_delete(await delete_memory(memory_id), memory_id, message_id, user)


@router.get("/profile", summary="查询用户档案记忆")
async def get_profile_memory(
    user: UserContext = Depends(get_current_user),
    workspace_id: str = Query("default", description="工作空间 id"),
):
    enabled = bool(_jx_settings.memory.enabled)
    content = (await profile_get(str(user.user_id), workspace_id) or "") if enabled else ""
    return success_response(
        data={
            "enabled": enabled,
            "workspace_id": workspace_id,
            "content_md": content,
            "length": len(content),
            "max_chars": _jx_settings.memory.profile_max_chars,
        }
    )


@router.get("/audit", summary="查询记忆审计记录")
def list_memory_audit(
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
    limit: int = Query(50, ge=1, le=500, description="返回行数上限"),
    action: str | None = Query(
        None, description="按 action 过滤：read/write/update/delete/write_rejected/forget"
    ),
    layer: str | None = Query(None, description="按 layer 过滤：L1/L2/L3/session"),
):
    if not _jx_settings.memory.audit_enabled:
        return success_response(data={"enabled": False, "items": [], "count": 0})
    from core.foundation.db.models import MemoryAudit

    q = db.query(MemoryAudit).filter(MemoryAudit.user_id == str(user.user_id))
    if action:
        q = q.filter(MemoryAudit.action == action)
    if layer:
        q = q.filter(MemoryAudit.layer == layer)
    items = [
        {
            "id": r.id,
            "ts": r.ts.isoformat() if r.ts else None,
            "actor": r.actor,
            "action": r.action,
            "layer": r.layer,
            "memory_id": r.memory_id,
            "workspace_id": r.workspace_id,
            "chat_id": r.chat_id,
            "confidentiality": r.confidentiality,
            "content_hash": r.content_hash,
            "reason": r.reason,
        }
        for r in q.order_by(MemoryAudit.ts.desc()).limit(limit).all()
    ]
    return success_response(data={"enabled": True, "items": items, "count": len(items)})


@router.get("/graph", summary="查询图谱记忆")
async def get_memory_graph(
    limit: int = Query(30, ge=1, le=200, description="返回关系条数"),
    project_id: Optional[str] = Query(None, description="若指定，返回该项目作用域的关系"),
    user: UserContext = Depends(get_current_user),
):
    if not (_jx_settings.memory.enabled and _jx_settings.memory.graph_enabled):
        return success_response(data={"enabled": False, "relations": [], "count": 0})
    ws_enabled, scope_user_id = await run_in_session(_graph_scope, str(user.user_id), project_id)
    if not ws_enabled:
        return success_response(data={"enabled": False, "relations": [], "count": 0})
    relations = await list_graph_relations(
        scope_user_id,
        workspace_id=f"project:{project_id}" if project_id else "default",
        limit=limit,
    )
    return success_response(data={"enabled": True, "relations": relations, "count": len(relations)})
