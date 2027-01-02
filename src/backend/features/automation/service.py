"""Scheduled tasks and their run history."""
import uuid
from typing import Any, Dict, List, Optional

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from core.foundation.infra.logging import get_logger
from core.foundation.infra.time import utc_now
from features.automation import scheduling
from features.automation.constants import SUMMARY_LIMIT_BRIEF
from features.automation.models import ScheduledTask, ScheduledTaskRun

logger = get_logger(__name__)


def truncate_summary(text: Optional[str], limit: Optional[int]) -> Optional[str]:
    return text[:limit] + "…" if limit and text and len(text) > limit else text


def _channel_target_fields(extra_data: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    try:
        from features.automation.delivery_targets import resolve_delivery_targets
        tgt = next((t for t in resolve_delivery_targets(extra_data or {}) if t.get("type") == "channel"), None)
    except Exception:  # noqa: BLE001
        tgt = None
    return {"channel_id": tgt.get("channel_id") if tgt else None, "conversation_id": tgt.get("conversation_id") if tgt else None}


class AutomationService:
    def __init__(self, db: Session):
        self.db = db

    def _finish(self, obj: Any = None, *, commit: bool = True) -> None:
        if commit:
            self.db.commit()
            if obj is not None:
                self.db.refresh(obj)
        else:
            self.db.flush()

    def create_task(
        self, *, user_id: str, task_type: str, prompt: Optional[str] = None,
        cron_expression: str, schedule_type: str = "recurring",
        name: Optional[str] = None, description: str = "", timezone: str = "Asia/Shanghai",
        enabled_mcp_ids: Optional[List[str]] = None, enabled_skill_ids: Optional[List[str]] = None,
        enabled_kb_ids: Optional[List[str]] = None, enabled_agent_ids: Optional[List[str]] = None,
        max_runs: Optional[int] = None, metadata: Optional[dict] = None, commit: bool = True,
        execution_location: Optional[str] = None, project_id: Optional[str] = None,
    ) -> ScheduledTask:
        from features.automation.execution import execution_metadata
        binding = execution_metadata(self.db, user_id, location=execution_location, project_id=project_id, prompt=prompt)
        recurring = schedule_type == "recurring"
        next_run = None if schedule_type == "manual" else scheduling.compute_next_run(cron_expression, timezone)
        if not recurring:
            max_runs = 1
        task = ScheduledTask(
            task_id=f"auto_{uuid.uuid4().hex[:16]}", user_id=user_id, task_type=task_type,
            prompt=prompt, cron_expression=cron_expression, recurring=recurring,
            schedule_type=schedule_type, timezone=timezone,
            enabled_mcp_ids=enabled_mcp_ids or [], enabled_skill_ids=enabled_skill_ids or [],
            enabled_kb_ids=enabled_kb_ids or [], enabled_agent_ids=enabled_agent_ids or [],
            status="active", next_run_at=next_run, max_runs=max_runs,
            name=name, description=description, extra_data={**(metadata or {}), **binding},
        )
        self.db.add(task)
        self._finish(task, commit=commit)
        return task

    def get_task(self, task_id: str, user_id: str) -> Optional[ScheduledTask]:
        task = self.db.query(ScheduledTask).filter(ScheduledTask.task_id == task_id).first()
        return task if task and task.user_id == user_id else None

    def get_task_by_id(self, task_id: str) -> Optional[ScheduledTask]:
        return self.db.query(ScheduledTask).filter(ScheduledTask.task_id == task_id).first()

    def list_tasks(
        self, user_id: str, status_filter: Optional[str] = None,
        sidebar_activated: Optional[bool] = None, limit: int = 50, offset: int = 0,
        project_id: Optional[str] = None,
    ) -> List[ScheduledTask]:
        q = self.db.query(ScheduledTask).filter(ScheduledTask.user_id == user_id)
        if status_filter:
            q = q.filter(ScheduledTask.status == status_filter)
        if sidebar_activated is not None:
            q = q.filter(ScheduledTask.sidebar_activated == sidebar_activated)
        q = q.order_by(ScheduledTask.created_at.desc(), ScheduledTask.task_id.desc())
        if project_id is None:
            return q.offset(offset).limit(limit).all()
        matched = [task for task in q.all() if (task.extra_data or {}).get("project_id") == project_id]
        return matched[offset:offset + limit]

    def recent_runs(self, task_ids: List[str], *, per_task: int, with_chat_only: bool = False) -> List[ScheduledTaskRun]:
        if not task_ids:
            return []
        rank = func.row_number().over(
            partition_by=ScheduledTaskRun.task_id,
            order_by=(ScheduledTaskRun.started_at.desc(), ScheduledTaskRun.run_id.desc()),
        ).label("rank")
        ranked = select(ScheduledTaskRun.run_id, rank).where(ScheduledTaskRun.task_id.in_(task_ids))
        if with_chat_only:
            ranked = ranked.where(ScheduledTaskRun.chat_id.isnot(None))
        ranked = ranked.subquery()
        return (
            self.db.query(ScheduledTaskRun)
            .join(ranked, ranked.c.run_id == ScheduledTaskRun.run_id)
            .filter(ranked.c.rank <= per_task)
            .order_by(ScheduledTaskRun.started_at.desc(), ScheduledTaskRun.run_id.desc()).all()
        )

    def latest_runs(self, task_ids: List[str]) -> Dict[str, Dict[str, Any]]:
        result: Dict[str, Dict[str, Any]] = {tid: {"latest_run": None, "latest_chat_run": None} for tid in task_ids}
        def brief(run: ScheduledTaskRun) -> Dict[str, Any]:
            item = self.run_to_dict(run, summary_limit=SUMMARY_LIMIT_BRIEF)
            item.pop("usage", None)
            return item
        for run in self.recent_runs(task_ids, per_task=1):
            result[run.task_id]["latest_run"] = brief(run)
        without_chat = [tid for tid, item in result.items() if not (item["latest_run"] or {}).get("chat_id")]
        for run in self.recent_runs(without_chat, per_task=1, with_chat_only=True):
            result[run.task_id]["latest_chat_run"] = brief(run)
        return result

    def user_recent_runs(self, user_id: str, *, per_task: int, limit: int) -> List[ScheduledTaskRun]:
        task_ids = [r[0] for r in self.db.query(ScheduledTask.task_id).filter(ScheduledTask.user_id == user_id)]
        return self.recent_runs(task_ids, per_task=per_task)[:limit]

    def update_task(self, task_id: str, user_id: str, *, commit: bool = True, **kwargs: Any) -> Optional[ScheduledTask]:
        task = self.get_task(task_id, user_id)
        if not task:
            return None
        if "prompt" in kwargs:
            from features.automation.execution import execution_metadata
            saved = task.extra_data or {}
            execution_metadata(self.db, user_id, location=saved.get("execution_location"), project_id=saved.get("project_id"), prompt=kwargs["prompt"])
        for k, v in kwargs.items():
            if hasattr(task, k):
                setattr(task, k, v)
        if "schedule_type" in kwargs:
            task.recurring = task.schedule_type == "recurring"
        if task.schedule_type == "manual":
            task.next_run_at = None
        elif "cron_expression" in kwargs or "schedule_type" in kwargs:
            task.next_run_at = scheduling.compute_next_run(task.cron_expression, task.timezone)
        task.updated_at = utc_now()
        self._finish(task, commit=commit)
        return task

    def update_task_system(self, task_id: str, **kwargs: Any) -> Optional[ScheduledTask]:
        task = self.get_task_by_id(task_id)
        if not task:
            return None
        for k, v in kwargs.items():
            if hasattr(task, k):
                setattr(task, k, v)
        task.updated_at = utc_now()
        self._finish(task)
        return task

    def delete_task(self, task_id: str, user_id: str, *, commit: bool = True) -> bool:
        task = self.db.query(ScheduledTask).filter(ScheduledTask.task_id == task_id, ScheduledTask.user_id == user_id).first()
        if not task:
            return False
        self._retire_task_chats(task_id, user_id)
        # SQLite does not enforce the foreign key's cascade.
        self.db.query(ScheduledTaskRun).filter(ScheduledTaskRun.task_id == task_id).delete(synchronize_session=False)
        self.db.delete(task)
        self._finish(commit=commit)
        return True

    def _retire_task_chats(self, task_id: str, user_id: str) -> None:
        import sqlalchemy as sa
        from core.foundation.db.models import ChatSession

        chat_ids = {
            cid for (cid,) in self.db.query(ScheduledTaskRun.chat_id).filter(
                ScheduledTaskRun.task_id == task_id, ScheduledTaskRun.chat_id.isnot(None)
            )
        }
        tagged = self.db.query(ChatSession).filter(
            ChatSession.user_id == user_id, ChatSession.deleted_at.is_(None),
            func.cast(ChatSession.extra_data, sa.Text).contains(task_id),
        )
        chat_ids.update(row.chat_id for row in tagged if (row.extra_data or {}).get("automation_task_id") == task_id)
        if chat_ids:
            self.db.query(ChatSession).filter(
                or_(ChatSession.chat_id.in_(chat_ids), ChatSession.parent_chat_id.in_(chat_ids)),
                ChatSession.user_id == user_id, ChatSession.deleted_at.is_(None),
            ).update({ChatSession.deleted_at: utc_now()}, synchronize_session=False)

    def pause_task(self, task_id: str, user_id: str) -> Optional[ScheduledTask]:
        task = self.get_task(task_id, user_id)
        if not task or task.status != "active":
            return None
        task.status = "paused"
        task.updated_at = utc_now()
        self._finish(task)
        return task

    def resume_task(self, task_id: str, user_id: str) -> Optional[ScheduledTask]:
        task = self.get_task(task_id, user_id)
        if not task or task.status not in ("paused", "disabled") or task.task_type == "plan":
            return None
        if task.status == "disabled":
            task.consecutive_failures = 0
            task.last_error = None
        task.status = "active"
        task.next_run_at = None if task.schedule_type == "manual" else scheduling.compute_next_run(task.cron_expression, task.timezone)
        task.updated_at = utc_now()
        self._finish(task)
        return task

    @staticmethod
    def _is_oneshot_done(task: ScheduledTask) -> bool:
        if task.schedule_type == "manual":
            return False
        return (task.schedule_type == "once") or (not task.recurring) or bool(task.max_runs and (task.run_count or 0) >= task.max_runs)

    def request_manual_trigger(self, task: ScheduledTask) -> None:
        task.manual_trigger_at = task.updated_at = utc_now()
        self.db.commit()

    def finalize_after_run(self, task_id: str) -> None:
        task = self.get_task_by_id(task_id)
        if not task or task.status == "disabled":
            return
        if self._is_oneshot_done(task):
            task.status = "completed"
            task.next_run_at = None
            task.updated_at = utc_now()
            self.db.commit()

    def record_run_complete(
        self, run_id: str, *, lease_token: str, status: str, chat_id: Optional[str] = None,
        result_summary: Optional[str] = None, error_message: Optional[str] = None,
        duration_ms: int = 0, usage: Optional[Dict] = None, commit: bool = True,
    ) -> Optional[ScheduledTaskRun]:
        from .runs import AutomationRunRepository
        return AutomationRunRepository(self.db).complete(
            run_id, lease_token=lease_token, status=status, chat_id=chat_id,
            result_summary=result_summary, error_message=error_message,
            duration_ms=duration_ms, usage=usage or {}, commit=commit,
        )

    def get_task_runs(self, task_id: str, user_id: str, limit: int = 10) -> List[ScheduledTaskRun]:
        if not self.get_task(task_id, user_id):
            return []
        return (
            self.db.query(ScheduledTaskRun).filter(ScheduledTaskRun.task_id == task_id)
            .order_by(ScheduledTaskRun.started_at.desc()).limit(limit).all()
        )

    @staticmethod
    def task_to_dict(task: ScheduledTask) -> Dict[str, Any]:
        from features.automation.execution import device_identity, instance_location
        extra = task.extra_data or {}
        location = extra.get("execution_location") or instance_location()
        return {
            **{k: extra.get(k) for k in ("execution_location", "device_id", "device_name", "project_id", "project_name", "project_local_path")},
            "execution_location": location,
            **(device_identity() if location == "local" and not extra.get("device_id") else {}),
            "task_id": task.task_id, "user_id": task.user_id, "task_type": task.task_type,
            "prompt": task.prompt, "cron_expression": task.cron_expression,
            "schedule_type": task.schedule_type or "recurring", "timezone": task.timezone,
            "enabled_mcp_ids": task.enabled_mcp_ids or [], "enabled_skill_ids": task.enabled_skill_ids or [],
            "enabled_kb_ids": task.enabled_kb_ids or [], "enabled_agent_ids": task.enabled_agent_ids or [],
            "status": task.status,
            "next_run_at": task.next_run_at.isoformat() if task.next_run_at else None,
            "last_run_at": task.last_run_at.isoformat() if task.last_run_at else None,
            "run_count": task.run_count or 0, "max_runs": task.max_runs,
            "consecutive_failures": task.consecutive_failures or 0, "max_failures": task.max_failures or 3,
            "last_error": task.last_error, "name": task.name, "description": task.description,
            "sidebar_activated": bool(task.sidebar_activated),
            **_channel_target_fields(task.extra_data),
            "created_at": task.created_at.isoformat() if task.created_at else None,
            "updated_at": task.updated_at.isoformat() if task.updated_at else None,
        }

    @staticmethod
    def run_to_dict(run: ScheduledTaskRun, *, summary_limit: Optional[int] = None) -> Dict[str, Any]:
        return {
            "run_id": run.run_id, "task_id": run.task_id, "status": run.status, "chat_id": run.chat_id,
            "result_summary": truncate_summary(run.result_summary, summary_limit),
            "error_message": run.error_message,
            "started_at": run.started_at.isoformat() if run.started_at else None,
            "completed_at": run.completed_at.isoformat() if run.completed_at else None,
            "duration_ms": run.duration_ms, "usage": run.usage or {},
        }
