"""Automation API routes — CRUD for scheduled tasks and their runs."""
from typing import List, Optional

from croniter import croniter
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from core.foundation.auth.backend import UserContext, get_current_user
from core.foundation.db.engine import get_db
from core.foundation.infra.exceptions import AccessDeniedError, AppException, BadRequestError
from core.foundation.infra.responses import created_response, success_response
from features.automation.constants import SUMMARY_LIMIT_LIST
from features.automation.service import AutomationService

router = APIRouter(prefix="/v1/automations", tags=["Automations"])


def _not_found(message: str) -> AppException:
    return AppException(code=40001, message=message, status_code=404, data={"resource_type": "automation"})


def _require_owned_channel(db: Session, channel_id: str, user_id: str) -> None:
    from integrations.channels.repository import ChannelConnectionRepository
    conn = ChannelConnectionRepository(db).get_by_id(channel_id)
    if conn is None or conn.owner_user_id != str(user_id):
        raise AccessDeniedError("无权投递到该渠道机器人")


class _AutomationFields(BaseModel):
    name: Optional[str] = Field(None, max_length=200)
    description: Optional[str] = None
    schedule_type: Optional[str] = Field(None, pattern=r"^(recurring|once|manual)$")
    prompt: Optional[str] = Field(None, max_length=5000)
    enabled_mcp_ids: Optional[List[str]] = None
    enabled_skill_ids: Optional[List[str]] = None
    enabled_kb_ids: Optional[List[str]] = None
    enabled_agent_ids: Optional[List[str]] = None
    channel_id: Optional[str] = None
    conversation_id: Optional[str] = None


class CreateAutomationRequest(_AutomationFields):
    task_type: str = Field(..., pattern=r"^(prompt|loop)$")
    loop_id: Optional[str] = None
    cron_expression: str = Field(..., min_length=9, max_length=100)
    timezone: str = "Asia/Shanghai"
    execution_location: Optional[str] = Field(None, pattern=r"^(local|cloud)$")
    project_id: Optional[str] = Field(None, max_length=64)
    max_runs: Optional[int] = None


class UpdateAutomationRequest(_AutomationFields):
    cron_expression: Optional[str] = Field(None, min_length=9, max_length=100)


@router.post("", summary="创建自动化任务")
def create_automation(req: CreateAutomationRequest, user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
    if not croniter.is_valid(req.cron_expression):
        raise BadRequestError("无效的 cron 表达式")
    if req.task_type == "prompt" and not req.prompt:
        raise BadRequestError("提示词类型任务必须提供 prompt")
    if req.task_type == "loop":
        if not req.loop_id:
            raise BadRequestError("循环类型任务必须提供 loop_id")
        from features.automation.loops import LoopService
        if not LoopService(db).get_loop(req.loop_id, user_id=user.user_id):
            raise _not_found("循环不存在或无权访问")

    task_metadata: Optional[dict] = {"loop_id": req.loop_id} if req.task_type == "loop" else None
    if req.channel_id and req.conversation_id:
        _require_owned_channel(db, req.channel_id, user.user_id)
        task_metadata = {
            **(task_metadata or {}),
            "delivery_targets": [{"type": "inapp"}, {"type": "channel", "channel_id": req.channel_id, "conversation_id": req.conversation_id}],
        }

    from features.automation.execution import execution_metadata
    import pytz
    try:
        pytz.timezone(req.timezone)
        execution_metadata(db, user.user_id, location=req.execution_location, project_id=req.project_id, prompt=req.prompt)
    except (ValueError, pytz.UnknownTimeZoneError) as exc:
        raise BadRequestError(str(exc)) from None

    task = AutomationService(db).create_task(
        user_id=user.user_id, task_type=req.task_type, prompt=req.prompt,
        cron_expression=req.cron_expression, schedule_type=req.schedule_type or "recurring",
        name=req.name, description=req.description or "", timezone=req.timezone,
        execution_location=req.execution_location, project_id=req.project_id,
        enabled_mcp_ids=req.enabled_mcp_ids, enabled_skill_ids=req.enabled_skill_ids,
        enabled_kb_ids=req.enabled_kb_ids, enabled_agent_ids=req.enabled_agent_ids,
        max_runs=req.max_runs, metadata=task_metadata,
    )
    return created_response(data=AutomationService.task_to_dict(task))


@router.get("", summary="自动化任务列表")
def list_automations(
    status: Optional[str] = None, sidebar_activated: Optional[bool] = None,
    project_id: Optional[str] = Query(None, max_length=64),
    include: Optional[str] = Query(None, pattern=r"^latest_run$"),
    limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0),
    user: UserContext = Depends(get_current_user), db: Session = Depends(get_db),
):
    svc = AutomationService(db)
    tasks = svc.list_tasks(user.user_id, status_filter=status, sidebar_activated=sidebar_activated, limit=limit, offset=offset, project_id=project_id)
    items = [AutomationService.task_to_dict(t) for t in tasks]
    if include == "latest_run":
        latest = svc.latest_runs([item["task_id"] for item in items])
        for item in items:
            item.update(latest[item["task_id"]])
    return success_response(data=items)


@router.get("/recent-runs", summary="最近执行记录（全部任务）")
def list_recent_runs(
    per_task: int = Query(10, ge=1, le=50), limit: int = Query(200, ge=1, le=500),
    user: UserContext = Depends(get_current_user), db: Session = Depends(get_db),
):
    runs = AutomationService(db).user_recent_runs(user.user_id, per_task=per_task, limit=limit)
    return success_response(data=[AutomationService.run_to_dict(r, summary_limit=SUMMARY_LIMIT_LIST) for r in runs])


@router.get("/{task_id}", summary="自动化任务详情")
def get_automation(task_id: str, user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
    task = AutomationService(db).get_task(task_id, user.user_id)
    if not task:
        raise _not_found("任务不存在")
    return success_response(data=AutomationService.task_to_dict(task))


@router.patch("/{task_id}", summary="更新自动化任务")
def update_automation(task_id: str, req: UpdateAutomationRequest, user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
    if req.cron_expression and not croniter.is_valid(req.cron_expression):
        raise BadRequestError("无效的 cron 表达式")
    updates = req.model_dump(exclude_none=True)
    deliver_touched = bool({"channel_id", "conversation_id"} & req.model_fields_set)
    updates.pop("channel_id", None)
    updates.pop("conversation_id", None)
    if not updates and not deliver_touched:
        raise BadRequestError("无更新字段")

    svc = AutomationService(db)
    if deliver_touched:
        task0 = svc.get_task(task_id, user.user_id)
        if not task0:
            raise _not_found("任务不存在")
        new_ed = dict(task0.extra_data or {})
        if isinstance(new_ed.get("delivery_targets"), list):
            new_ed["delivery_targets"] = [t for t in new_ed["delivery_targets"] if not (isinstance(t, dict) and t.get("type") == "channel")]
            if not new_ed["delivery_targets"]:
                new_ed.pop("delivery_targets")
        if req.channel_id and req.conversation_id:
            _require_owned_channel(db, req.channel_id, user.user_id)
            new_ed.setdefault("delivery_targets", [{"type": "inapp"}]).append(
                {"type": "channel", "channel_id": req.channel_id, "conversation_id": req.conversation_id}
            )
        updates["extra_data"] = new_ed

    try:
        task = svc.update_task(task_id, user.user_id, **updates)
    except ValueError as exc:
        raise BadRequestError(str(exc)) from None
    if not task:
        raise _not_found("任务不存在")
    return success_response(data=AutomationService.task_to_dict(task))


@router.delete("/{task_id}", summary="删除自动化任务")
def delete_automation(task_id: str, user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
    if not AutomationService(db).delete_task(task_id, user.user_id):
        raise _not_found("任务不存在")
    return success_response(message="已删除")


def _transition(db: Session, method: str, task_id: str, user_id: str, error_msg: str):
    task = getattr(AutomationService(db), method)(task_id, user_id)
    if not task:
        raise BadRequestError(error_msg)
    return success_response(data=AutomationService.task_to_dict(task))


@router.post("/{task_id}/pause", summary="暂停自动化任务")
def pause_automation(task_id: str, user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
    return _transition(db, "pause_task", task_id, user.user_id, "任务不存在或不可暂停")


@router.post("/{task_id}/resume", summary="恢复自动化任务")
def resume_automation(task_id: str, user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
    return _transition(db, "resume_task", task_id, user.user_id, "任务不存在或不可恢复")


@router.post("/{task_id}/trigger", summary="手动触发自动化任务")
def trigger_automation(task_id: str, user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
    svc = AutomationService(db)
    task = svc.get_task(task_id, user.user_id)
    if not task:
        raise _not_found("任务不存在")
    if task.status not in ("active", "paused"):
        raise BadRequestError(f"任务状态为 '{task.status}'，无法手动触发")
    svc.request_manual_trigger(task)
    return success_response(message="已触发执行")


@router.get("/{task_id}/runs", summary="自动化任务运行历史")
def get_automation_runs(
    task_id: str, limit: int = Query(10, ge=1, le=100),
    user: UserContext = Depends(get_current_user), db: Session = Depends(get_db),
):
    runs = AutomationService(db).get_task_runs(task_id, user.user_id, limit=limit)
    return success_response(data=[AutomationService.run_to_dict(r, summary_limit=SUMMARY_LIMIT_LIST) for r in runs])
