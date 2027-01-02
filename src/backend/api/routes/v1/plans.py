"""Plan mode API routes — generate and execute structured plans."""

from typing import Any, Dict, List, Optional

import api.transports.run_sse as run_sse
import orchestration.plans.admission as admission
from core.chat.admission.session_context import ChatBinding, ensure_chat_session
from core.chat.plans.service import PlanService
from core.chat.service import ChatService
from core.foundation.auth.backend import UserContext, get_current_user
from core.foundation.auth.model_selection import (
    UserModelSelectionError,
    resolve_user_model_provider_id,
)
from core.foundation.db.engine import get_db
from core.foundation.db.reserved_chats import side_chat
from core.foundation.db.threads import run_db, run_in_session
from core.foundation.infra.logging import get_logger
from core.foundation.infra.responses import sse_response, success_response
from core.models.selection import resolve_effective_chat_model_name
from core.runs import control
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

logger = get_logger(__name__)
router = APIRouter(prefix="/v1/plans", tags=["Plans"])


class HistoryMessage(BaseModel):
    role: str
    content: str


class PlanAttachment(BaseModel):
    name: str
    mime_type: str = ""
    file_id: str = Field(..., min_length=1)


class _PlanScopeBase(BaseModel):
    enabled_mcp_ids: Optional[List[str]] = None
    enabled_skill_ids: Optional[List[str]] = None
    enabled_kb_ids: Optional[List[str]] = None
    enabled_agent_ids: Optional[List[str]] = None
    chat_id: Optional[str] = None
    history_messages: Optional[List[HistoryMessage]] = None
    project_id: Optional[str] = Field(default=None, description="挂载项目 ID", max_length=64)


class GeneratePlanRequest(_PlanScopeBase):
    task_description: str = Field(..., min_length=1, max_length=5000)
    model_name: str = "qwen"
    model_provider_id: Optional[str] = Field(default=None, description="用户端选择的模型供应商 ID", max_length=64)
    attachments: Optional[List[PlanAttachment]] = None
    suppress_user_echo: bool = Field(default=False, description="主智能体自动进入计划模式时不落库为用户消息")


class ExecutePlanRequest(_PlanScopeBase):
    pass


class UpdatePlanRequest(BaseModel):
    status: Optional[str] = None
    title: Optional[str] = None
    steps: Optional[List[Dict[str, Any]]] = None


def _get_plan_or_404(svc: PlanService, plan_id: str, user_id: str):
    plan = svc.get_plan(plan_id, user_id)
    if not plan:
        raise HTTPException(status_code=404, detail="计划不存在")
    return plan


def _ensure_plan_session(
    db: Session, chat_id: Optional[str], user_id: str, title_seed: str, project_id: Optional[str] = None,
) -> Optional[str]:
    """The chat a plan writes to, created on first use under the rules of the chat entry:
    another user's chat, a read-only share and module-owned chats are refused with 403."""
    if not chat_id or side_chat(chat_id):
        return None
    try:
        ensure_chat_session(
            ChatService(db), chat_id, user_id, title_seed,
            ChatBinding(plan_chat=True, project_id=project_id),
        )
        return chat_id
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("Failed to ensure plan session: %s", exc)
        return None


def _save_plan_message(
    db: Session, chat_id: Optional[str], role: str, content: str,
    model: Optional[str] = None, extra_data: Optional[Dict] = None,
    tool_calls: Optional[List[Dict]] = None, usage: Optional[Dict] = None,
) -> None:
    if not chat_id or not content:
        return
    try:
        ChatService(db).add_message(
            chat_id=chat_id, role=role, content=content, model=model,
            extra_data=extra_data, tool_calls=tool_calls, usage=usage,
        )
    except Exception as exc:
        logger.warning("Failed to save plan message: %s", exc)


def _load_chat_history(
    db: Session, chat_id: Optional[str], user_id: str, history_messages: Optional[List[HistoryMessage]] = None,
) -> List[Dict[str, Any]]:
    from core.foundation.db.reserved_chats import reserved_chat_owner

    if chat_id and not reserved_chat_owner(chat_id):
        try:
            from core.chat.compaction.service import load_session_history

            if history := load_session_history(ChatService(db), chat_id, user_id):
                return history
        except Exception as exc:
            logger.warning("Failed to load chat history from DB: %s", exc)
    if history_messages:
        return [{"role": m.role, "content": m.content} for m in history_messages if m.content]
    return []


@router.post("/generate", summary="生成计划（SSE 流式）")
async def generate_plan(req: GeneratePlanRequest, user: UserContext = Depends(get_current_user)):
    """SSE stream — generate a structured plan from a task description."""
    def prepare(db: Session):
        db_chat_id = _ensure_plan_session(db, req.chat_id, user.user_id, req.task_description, project_id=req.project_id)
        if not db_chat_id:
            raise HTTPException(status_code=400, detail="chat_id 必填，无法创建后台生成任务")
        try:
            selected_provider = resolve_user_model_provider_id(db, req.model_provider_id, user_id=user.user_id)
        except UserModelSelectionError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        actual_model = resolve_effective_chat_model_name(selected_provider, fallback_model_name=req.model_name)
        if not req.suppress_user_echo:
            _save_plan_message(
                db, db_chat_id, "user", req.task_description, model=actual_model,
                extra_data={"model_provider_id": selected_provider} if selected_provider else None,
            )
        session_messages = _load_chat_history(db, req.chat_id, user.user_id, req.history_messages)
        logger.warning("[plan-generate] chat_id=%s, loaded %d history messages", req.chat_id, len(session_messages))
        return db_chat_id, actual_model, selected_provider, session_messages

    db_chat_id, actual_model, selected_provider, session_messages = await run_in_session(prepare)
    uploaded_files = [a.model_dump() for a in req.attachments if a.file_id] if req.attachments else None
    run = await admission.start_plan_generate_run(
        chat_id=db_chat_id, user_id=user.user_id, task_description=req.task_description,
        model_name=actual_model, model_provider_id=selected_provider,
        enabled_mcp_ids=req.enabled_mcp_ids, enabled_skill_ids=req.enabled_skill_ids,
        enabled_kb_ids=req.enabled_kb_ids, enabled_agent_ids=req.enabled_agent_ids,
        session_messages=session_messages, uploaded_files=uploaded_files,
    )
    return sse_response(run_sse.follow_run_as_sse(
        run.run_id, chat_id=db_chat_id,
        error_event_factory=lambda reason: {"type": "plan_error", "error": reason},
    ))


@router.get("", summary="计划列表")
def list_plans(
    user: UserContext = Depends(get_current_user), db: Session = Depends(get_db),
    limit: int = 20, offset: int = 0,
):
    """分页列出当前用户的全部计划。"""
    plans = PlanService(db).list_plans(user.user_id, limit=limit, offset=offset)
    return success_response(data=[PlanService.plan_to_dict(p) for p in plans])


@router.get("/{plan_id}", summary="计划详情")
def get_plan(plan_id: str, user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
    """获取指定计划的详情，含全部步骤；计划不存在返回 404。"""
    return success_response(data=PlanService.plan_to_dict(_get_plan_or_404(PlanService(db), plan_id, user.user_id)))


@router.patch("/{plan_id}", summary="更新计划")
def update_plan(
    plan_id: str, req: UpdatePlanRequest,
    user: UserContext = Depends(get_current_user), db: Session = Depends(get_db),
):
    """更新计划：可改标题、审批（approved）/ 取消（cancelled）状态，或整体替换步骤列表。"""
    svc = PlanService(db)
    _get_plan_or_404(svc, plan_id, user.user_id)
    if req.steps is not None:
        svc.replace_steps(plan_id, req.steps)
    updates = {}
    if req.status is not None:
        valid = {"approved", "cancelled"}
        if req.status not in valid:
            raise HTTPException(status_code=400, detail=f"只能设置状态为: {', '.join(valid)}")
        updates["status"] = req.status
    if req.title is not None:
        updates["title"] = req.title
    if updates:
        svc.update_plan(plan_id, **updates)
    return success_response(data=PlanService.plan_to_dict(svc.get_plan(plan_id, user.user_id)))


@router.delete("/{plan_id}", summary="删除计划")
def delete_plan(plan_id: str, user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
    """删除指定计划及其全部步骤；计划不存在返回 404。"""
    if not PlanService(db).delete_plan(plan_id, user.user_id):
        raise HTTPException(status_code=404, detail="计划不存在")
    return success_response(message="已删除")


@router.post("/{plan_id}/execute", summary="执行计划（SSE 流式）")
async def execute_plan(
    plan_id: str, req: ExecutePlanRequest = ExecutePlanRequest(),
    user: UserContext = Depends(get_current_user),
):
    """SSE stream — execute an approved plan step by step."""
    def prepare(db: Session):
        plan = _get_plan_or_404(PlanService(db), plan_id, user.user_id)
        if plan.status != "approved":
            raise HTTPException(status_code=400, detail=f"计划状态为 '{plan.status}'，需要先审批")
        db_chat_id = _ensure_plan_session(db, req.chat_id, user.user_id, plan.title, project_id=req.project_id)
        if not db_chat_id:
            raise HTTPException(status_code=400, detail="chat_id 必填，无法创建后台执行任务")
        actual_model = resolve_effective_chat_model_name() or "qwen"
        _save_plan_message(db, db_chat_id, "user", "确认执行", model=actual_model)
        session_messages = _load_chat_history(db, req.chat_id, user.user_id, req.history_messages)
        logger.warning("[plan-execute] chat_id=%s, loaded %d history messages", req.chat_id, len(session_messages))
        return db_chat_id, actual_model, session_messages

    db_chat_id, actual_model, session_messages = await run_in_session(prepare)
    run = await admission.start_plan_execute_run(
        plan_id=plan_id, chat_id=db_chat_id, user_id=user.user_id,
        enabled_mcp_ids=req.enabled_mcp_ids, enabled_skill_ids=req.enabled_skill_ids,
        enabled_kb_ids=req.enabled_kb_ids, enabled_agent_ids=req.enabled_agent_ids,
        session_messages=session_messages, model_name=actual_model,
    )
    return sse_response(run_sse.follow_run_as_sse(
        run.run_id, chat_id=db_chat_id,
        error_event_factory=lambda reason: {"type": "plan_error", "plan_id": plan_id, "error": reason},
    ))


@router.post("/{plan_id}/cancel", summary="取消计划")
async def cancel_plan(plan_id: str, user: UserContext = Depends(get_current_user)):
    """Cancel a running plan — 同时杀掉关联的后台 chat_run（如果有）。"""
    def cancel(db: Session) -> None:
        svc = PlanService(db)
        plan = _get_plan_or_404(svc, plan_id, user.user_id)
        if plan.status not in ("running", "approved", "draft"):
            raise HTTPException(status_code=400, detail=f"计划状态为 '{plan.status}'，无法取消")
        svc.update_plan(plan_id, status="cancelled")

    await run_in_session(cancel)
    run = await run_db(admission.get_run_by_plan_id, plan_id, user.user_id)
    if run is not None:
        try:
            await control.cancel_run(run.run_id, user_id=user.user_id)
        except control.ChatRunPermissionDenied:
            pass
        except Exception as exc:
            logger.warning("plan_cancel_run_failed: plan_id=%s run_id=%s err=%s", plan_id, run.run_id, exc)
    return success_response(message="已取消")
