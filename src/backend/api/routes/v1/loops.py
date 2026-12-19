"""Autonomous Loop API — lifecycle of long-running autonomous loops (open in CE)."""

from typing import Any, Dict, List, Optional

import api.transports.run_sse as run_sse
import core.runs.runtime as runtime
import orchestration.loops.admission as admission
from core.auth.backend import UserContext, get_current_user
from core.chat.service import ChatService
from core.db.engine import get_db
from core.db.threads import run_in_session
from core.infra.logging import get_logger
from core.infra.responses import sse_response, success_response
from fastapi import APIRouter, Depends, HTTPException
from features.automation.loops import LoopService
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

logger = get_logger(__name__)
router = APIRouter(prefix="/v1/loops", tags=["AutonomousLoop"])

_VALID_LOOP_MODES = frozenset({"turbo", "fast", "low", "medium", "high", "xhigh", "max"})
_ACTIVE_LOOP_STATUSES = ("running", "created", "interrupted", "awaiting_human")


def _require_loop_cap(db: Session, user_id: str) -> None:
    from core.auth.capabilities import resolve_user_capabilities

    if not resolve_user_capabilities(db, user_id).get("can_run_autonomous_loop", False):
        raise HTTPException(status_code=403, detail="无自主循环权限（can_run_autonomous_loop）")


def _get_loop_or_404(svc: LoopService, loop_id: str, user_id: str):
    loop = svc.get_loop(loop_id, user_id=user_id)
    if not loop:
        raise HTTPException(status_code=404, detail="loop not found")
    return loop


class GoalSpecIn(BaseModel):
    objective: str
    acceptance_criteria: List[str] = Field(default_factory=list)


class BudgetIn(BaseModel):
    max_iters: int = 0
    max_wall_clock_s: float = 0.0
    max_tokens: int = 0


class CreateLoopReq(BaseModel):
    title: str = ""
    goal_spec: GoalSpecIn
    budget: BudgetIn = Field(default_factory=BudgetIn)
    chat_id: Optional[str] = None
    project_id: Optional[str] = None


class StartLoopReq(BaseModel):
    model_name: Optional[str] = None
    model_provider_id: Optional[str] = None
    evaluator_model: Optional[str] = None
    worker_max_iters: int = 15
    hitl_enabled: bool = False
    enable_thinking: bool = False
    chat_mode: Optional[str] = None


class SteerLoopReq(BaseModel):
    message: str


def _loop_dict(loop) -> Dict[str, Any]:
    return {
        "loop_id": loop.loop_id, "title": loop.title, "status": loop.status,
        "goal_spec": loop.goal_spec, "budget": loop.budget,
        "iteration_count": loop.iteration_count, "tokens_spent": loop.tokens_spent,
        "final_score": float(loop.final_score) if loop.final_score is not None else None,
        "result_summary": loop.result_summary, "chat_id": loop.chat_id,
        "created_at": loop.created_at.isoformat() if loop.created_at else None,
    }


@router.post("", summary="创建自主循环")
def create_loop(req: CreateLoopReq, db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    _require_loop_cap(db, user.user_id)
    loop = LoopService(db).create_loop(
        user_id=user.user_id, title=req.title, goal_spec=req.goal_spec.model_dump(),
        budget=req.budget.model_dump(), chat_id=req.chat_id, project_id=req.project_id,
    )
    return success_response(_loop_dict(loop))


@router.get("", summary="循环列表")
def list_loops(db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    return success_response([_loop_dict(x) for x in LoopService(db).list_loops(user.user_id)])


@router.get("/{loop_id}", summary="循环详情")
def get_loop(loop_id: str, db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    return success_response(_loop_dict(_get_loop_or_404(LoopService(db), loop_id, user.user_id)))


@router.get("/{loop_id}/iterations", summary="循环审计轨迹")
def get_iterations(loop_id: str, db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    svc = LoopService(db)
    _get_loop_or_404(svc, loop_id, user.user_id)
    return success_response([
        {
            "seq": it.seq, "verdict": it.verdict,
            "score": float(it.score) if it.score is not None else None,
            "reasoning": it.reasoning, "tool_calls": it.tool_calls,
            "tokens": it.tokens, "decided_by": it.decided_by,
        }
        for it in svc.list_iterations(loop_id)
    ])


def _launch_params(db: Session, loop_id: str, req: StartLoopReq, user: UserContext, is_resume: bool) -> dict:
    _require_loop_cap(db, user.user_id)
    svc = LoopService(db)
    loop = _get_loop_or_404(svc, loop_id, user.user_id)
    chat_id = loop.chat_id or f"loopchat_{loop_id}"
    try:
        ChatService(db).ensure_session(
            chat_id=chat_id, user_id=user.user_id, title=f"[自主循环] {loop.title}",
            extra_data={"autonomous_loop": True, "loop_id": loop_id},
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("ensure loop session failed: %s", exc)
    if not loop.chat_id:
        loop.chat_id = chat_id
        db.commit()

    saved = svc.get_start_params(loop_id) if is_resume else {}
    from core.auth.model_selection import resolve_user_model_provider_id

    model_provider_id = resolve_user_model_provider_id(
        db, req.model_provider_id or saved.get("model_provider_id"), user_id=user.user_id
    )
    chat_mode = (req.chat_mode or "").strip().lower() or None
    if chat_mode not in _VALID_LOOP_MODES:
        chat_mode = None
    if chat_mode is None and is_resume:
        chat_mode = (saved.get("chat_mode") or "").strip().lower() or None
    return dict(
        loop_id=loop_id, chat_id=chat_id, user_id=user.user_id,
        goal_spec=loop.goal_spec or {}, budget=loop.budget or {},
        model_name=req.model_name or saved.get("model_name"),
        model_provider_id=model_provider_id,
        evaluator_model=req.evaluator_model or saved.get("evaluator_model"),
        worker_max_iters=req.worker_max_iters if req.worker_max_iters != 15 else int(saved.get("worker_max_iters") or req.worker_max_iters),
        hitl_enabled=req.hitl_enabled or bool(saved.get("hitl_enabled")),
        enable_thinking=(chat_mode not in ("fast", "turbo")) if chat_mode else req.enable_thinking,
        chat_mode=chat_mode, is_resume=is_resume,
        project_id=(loop.extra_data or {}).get("project_id") if loop.extra_data else None,
    )


async def _launch_loop(loop_id: str, req: StartLoopReq, user: UserContext, is_resume: bool = False):
    params = await run_in_session(_launch_params, loop_id, req, user, is_resume)
    run = await admission.start_autonomous_loop_run(**params)
    return sse_response(run_sse.follow_run_as_sse(
        run.run_id, chat_id=params["chat_id"],
        error_event_factory=lambda reason: {"type": "loop_error", "loop_id": loop_id, "error": reason},
    ))


@router.post("/{loop_id}/start", summary="启动循环（SSE 流式）")
async def start_loop(loop_id: str, req: StartLoopReq, user: UserContext = Depends(get_current_user)):
    return await _launch_loop(loop_id, req, user)


@router.post("/{loop_id}/resume", summary="续跑循环（HITL 批准后 / 崩溃后，从 feature_list.json 断点续跑）")
async def resume_loop(loop_id: str, req: StartLoopReq, user: UserContext = Depends(get_current_user)):
    return await _launch_loop(loop_id, req, user, is_resume=True)


@router.post("/{loop_id}/steer", summary="运行中追加指令（下一轮 worker 开工前生效）")
def steer_loop(
    loop_id: str, req: SteerLoopReq,
    db: Session = Depends(get_db), user: UserContext = Depends(get_current_user),
):
    svc = LoopService(db)
    loop = _get_loop_or_404(svc, loop_id, user.user_id)
    if loop.status not in _ACTIVE_LOOP_STATUSES:
        raise HTTPException(status_code=400, detail=f"loop 已终态（{loop.status}），无法追加指令")
    if not svc.push_steering(loop_id, req.message):
        raise HTTPException(status_code=400, detail="指令为空")
    return success_response({"queued": True})


def _cancel_target(db: Session, loop_id: str, user_id: str):
    loop = _get_loop_or_404(LoopService(db), loop_id, user_id)
    chat_id = loop.chat_id or f"loopchat_{loop_id}"
    if run := runtime.get_active_run_for_chat(chat_id, user_id=user_id):
        return run.run_id, None
    if loop.status in _ACTIVE_LOOP_STATUSES:
        loop.status = "cancelled"
        db.commit()
        return None, {"cancelled": True, "note": "无活跃任务，已直接归位为 cancelled"}
    return None, {"cancelled": False, "status": loop.status}


@router.post("/{loop_id}/cancel", summary="取消循环")
async def cancel_loop(loop_id: str, user: UserContext = Depends(get_current_user)):
    run_id, settled = await run_in_session(_cancel_target, loop_id, user.user_id)
    if settled is not None:
        return success_response(settled)
    return success_response({"cancelled": await runtime.cancel_run(run_id, user_id=user.user_id)})
