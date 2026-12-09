"""Automation service — CRUD for scheduled tasks and run history."""

from typing import Optional, List, Dict, Any
from core.infra.time import utc_now
import uuid

from features.automation import scheduling
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from features.automation.models import ScheduledTask, ScheduledTaskRun
from core.infra.logging import get_logger

logger = get_logger(__name__)

# ── 运行结果摘要截断策略（单一真源）────────────────────────────────────
# ScheduledTaskRun.result_summary 存的是**全文**：它同时是渠道（钉钉/飞书等）投递的正文，
# 在写库/执行侧截断会让定时消息只发出开头一段。所以截断一律发生在展示侧，且统一走
# truncate_summary，保证各处「被截断」的观感一致（都带省略号）。
SUMMARY_LIMIT_LIST = 500  # 运行历史列表：前端只做两行 line-clamp 展示
SUMMARY_LIMIT_BRIEF = 200  # 通知中心卡片 / MCP brief：进模型上下文或小卡片，要更短


def truncate_summary(text: Optional[str], limit: Optional[int]) -> Optional[str]:
    """按 limit 截断展示用摘要；``limit`` 为 None/0 表示不截断，原样返回。"""
    if not limit or not text or len(text) <= limit:
        return text
    return text[:limit] + "…"


def _channel_target_fields(extra_data: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Parse the first channel delivery target from a task's extra_data, filling in
    {channel_id, conversation_id}.

    Reads delivery_targets for the frontend edit form. Without a channel target,
    both fields are None.
    """
    try:
        from features.automation.delivery_targets import resolve_delivery_targets

        tgt = next(
            (t for t in resolve_delivery_targets(extra_data or {}) if t.get("type") == "channel"),
            None,
        )
    except Exception:  # noqa: BLE001
        tgt = None
    return {
        "channel_id": tgt.get("channel_id") if tgt else None,
        "conversation_id": tgt.get("conversation_id") if tgt else None,
    }




class AutomationService:
    """Service for scheduled-task operations."""

    def __init__(self, db: Session):
        self.db = db

    # ── Task CRUD ──────────────────────────────────────────────────

    def create_task(
        self,
        *,
        user_id: str,
        task_type: str,
        prompt: Optional[str] = None,
        cron_expression: str,
        schedule_type: str = "recurring",
        name: Optional[str] = None,
        description: str = "",
        timezone: str = "Asia/Shanghai",
        enabled_mcp_ids: Optional[List[str]] = None,
        enabled_skill_ids: Optional[List[str]] = None,
        enabled_kb_ids: Optional[List[str]] = None,
        enabled_agent_ids: Optional[List[str]] = None,
        max_runs: Optional[int] = None,
        metadata: Optional[dict] = None,
        commit: bool = True,
        execution_location: Optional[str] = None,
        project_id: Optional[str] = None,
    ) -> ScheduledTask:
        from features.automation.execution import execution_metadata
        binding = execution_metadata(self.db, user_id, location=execution_location,
                                     project_id=project_id, prompt=prompt)
        task_id = f"auto_{uuid.uuid4().hex[:16]}"

        # schedule_type is the sole authority; the recurring column is derived from it (only "recurring" is a periodic task).
        recurring = schedule_type == "recurring"

        # Manual tasks are never auto-scheduled; next_run_at stays NULL so scheduler skips them.
        if schedule_type == "manual":
            next_run = None
        else:
            next_run = scheduling.compute_next_run(cron_expression, timezone)

        if not recurring:
            max_runs = 1

        task = ScheduledTask(
            task_id=task_id,
            user_id=user_id,
            task_type=task_type,
            prompt=prompt,
            cron_expression=cron_expression,
            recurring=recurring,
            schedule_type=schedule_type,
            timezone=timezone,
            enabled_mcp_ids=enabled_mcp_ids or [],
            enabled_skill_ids=enabled_skill_ids or [],
            enabled_kb_ids=enabled_kb_ids or [],
            enabled_agent_ids=enabled_agent_ids or [],
            status="active",
            next_run_at=next_run,
            max_runs=max_runs,
            name=name,
            description=description,
            extra_data={**(metadata or {}), **binding},
        )
        self.db.add(task)
        if commit:
            self.db.commit()
            self.db.refresh(task)
        else:
            self.db.flush()
        return task

    def get_task(self, task_id: str, user_id: str) -> Optional[ScheduledTask]:
        task = self.db.query(ScheduledTask).filter(ScheduledTask.task_id == task_id).first()
        if task and task.user_id != user_id:
            return None
        return task

    def get_task_by_id(self, task_id: str) -> Optional[ScheduledTask]:
        """Get task without ownership check (for scheduler)."""
        return self.db.query(ScheduledTask).filter(ScheduledTask.task_id == task_id).first()

    def list_tasks(
        self,
        user_id: str,
        status_filter: Optional[str] = None,
        sidebar_activated: Optional[bool] = None,
        limit: int = 50,
        offset: int = 0,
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
        # project_id lives in extra_data (JSON); filtering in Python keeps SQLite and
        # PostgreSQL identical. One user's task list is small enough to scan.
        matched = [task for task in q.all() if (task.extra_data or {}).get("project_id") == project_id]
        return matched[offset:offset + limit]

    def recent_runs(
        self,
        task_ids: List[str],
        *,
        per_task: int,
        with_chat_only: bool = False,
    ) -> List[ScheduledTaskRun]:
        """The newest ``per_task`` runs of each task, in one query (callers have checked ownership)."""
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
            .order_by(ScheduledTaskRun.started_at.desc(), ScheduledTaskRun.run_id.desc())
            .all()
        )

    def latest_runs(self, task_ids: List[str]) -> Dict[str, Dict[str, Any]]:
        """``{task_id: {"latest_run": dict|None, "latest_chat_run": dict|None}}`` in two queries.

        ``latest_chat_run`` is the newest run that has a conversation to open, sent only
        when ``latest_run`` itself has none. The list shows one line per task, so summaries
        use the brief limit: the task list is polled and should stay small.
        """
        result: Dict[str, Dict[str, Any]] = {
            task_id: {"latest_run": None, "latest_chat_run": None} for task_id in task_ids
        }
        def brief(run: ScheduledTaskRun) -> Dict[str, Any]:
            item = self.run_to_dict(run, summary_limit=SUMMARY_LIMIT_BRIEF)
            item.pop("usage", None)  # token counts are shown only in a run's own detail
            return item

        for run in self.recent_runs(task_ids, per_task=1):
            result[run.task_id]["latest_run"] = brief(run)
        without_chat = [task_id for task_id, item in result.items()
                        if not (item["latest_run"] or {}).get("chat_id")]
        for run in self.recent_runs(without_chat, per_task=1, with_chat_only=True):
            result[run.task_id]["latest_chat_run"] = brief(run)
        return result

    def user_recent_runs(self, user_id: str, *, per_task: int, limit: int) -> List[ScheduledTaskRun]:
        """Recent runs across all of a user's tasks, at most ``per_task`` from each task."""
        task_ids = [
            row[0] for row in self.db.query(ScheduledTask.task_id).filter(ScheduledTask.user_id == user_id)
        ]
        return self.recent_runs(task_ids, per_task=per_task)[:limit]

    def update_task(
        self,
        task_id: str,
        user_id: str,
        *,
        commit: bool = True,
        **kwargs: Any,
    ) -> Optional[ScheduledTask]:
        task = self.get_task(task_id, user_id)
        if not task:
            return None
        if "prompt" in kwargs:
            from features.automation.execution import execution_metadata
            saved = task.extra_data or {}
            execution_metadata(self.db, user_id, location=saved.get("execution_location"),
                               project_id=saved.get("project_id"), prompt=kwargs["prompt"])
        for k, v in kwargs.items():
            if hasattr(task, k):
                setattr(task, k, v)
        # If schedule_type changed, re-derive the recurring column to keep the two consistent (read by the scheduler).
        if "schedule_type" in kwargs:
            task.recurring = task.schedule_type == "recurring"
        # Manual tasks never fire automatically — clear next_run_at regardless of cron.
        # For recurring/once, recompute if cron or schedule_type changed.
        if task.schedule_type == "manual":
            task.next_run_at = None
        elif "cron_expression" in kwargs or "schedule_type" in kwargs:
            task.next_run_at = scheduling.compute_next_run(task.cron_expression, task.timezone)
        task.updated_at = utc_now()
        if commit:
            self.db.commit()
            self.db.refresh(task)
        else:
            self.db.flush()
        return task

    def update_task_system(self, task_id: str, **kwargs: Any) -> Optional[ScheduledTask]:
        """Update task fields without ownership check (for scheduler)."""
        task = self.get_task_by_id(task_id)
        if not task:
            return None
        for k, v in kwargs.items():
            if hasattr(task, k):
                setattr(task, k, v)
        task.updated_at = utc_now()
        self.db.commit()
        self.db.refresh(task)
        return task

    def delete_task(self, task_id: str, user_id: str, *, commit: bool = True) -> bool:
        task = (
            self.db.query(ScheduledTask)
            .filter(
                ScheduledTask.task_id == task_id,
                ScheduledTask.user_id == user_id,
            )
            .first()
        )
        if not task:
            return False
        self._retire_task_chats(task_id, user_id)
        self.db.delete(task)
        if commit:
            self.db.commit()
        else:
            self.db.flush()
        return True

    def _retire_task_chats(self, task_id: str, user_id: str) -> None:
        """Soft-delete the conversations a task leaves behind (its run chats and setup chat).

        They are reachable only under their task: kept, the scheduled-task sidebar went on
        listing a task that no longer exists, and opening it answered 404. Their run rows
        go with the task (ON DELETE CASCADE), so the chat ids are collected first.
        """
        import sqlalchemy as sa

        from core.db.models import ChatSession

        chat_ids = {
            chat_id
            for (chat_id,) in self.db.query(ScheduledTaskRun.chat_id).filter(
                ScheduledTaskRun.task_id == task_id, ScheduledTaskRun.chat_id.isnot(None)
            )
        }
        # Dialect-portable JSON probe, confirmed on the parsed value below.
        tagged = self.db.query(ChatSession).filter(
            ChatSession.user_id == user_id,
            ChatSession.deleted_at.is_(None),
            func.cast(ChatSession.extra_data, sa.Text).contains(task_id),
        )
        chat_ids.update(
            row.chat_id
            for row in tagged
            if (row.extra_data or {}).get("automation_task_id") == task_id
        )
        if chat_ids:
            # Side chats opened on these chats go with them (as ``ChatSessionRepository.soft_delete`` does).
            self.db.query(ChatSession).filter(
                or_(ChatSession.chat_id.in_(chat_ids), ChatSession.parent_chat_id.in_(chat_ids)),
                ChatSession.user_id == user_id,
                ChatSession.deleted_at.is_(None),
            ).update({ChatSession.deleted_at: utc_now()}, synchronize_session=False)

    def pause_task(self, task_id: str, user_id: str) -> Optional[ScheduledTask]:
        task = self.get_task(task_id, user_id)
        if not task or task.status != "active":
            return None
        task.status = "paused"
        task.updated_at = utc_now()
        self.db.commit()
        self.db.refresh(task)
        return task

    def resume_task(self, task_id: str, user_id: str) -> Optional[ScheduledTask]:
        """Resume a paused task, or re-enable one auto-disabled after repeated failures.

        Re-enabling clears the failure streak; otherwise the next single failure
        would disable the task again straight away.
        """
        task = self.get_task(task_id, user_id)
        if not task or task.status not in ("paused", "disabled"):
            return None
        if task.task_type == "plan":
            # Plan automations were retired (migration autonoplan01); they stay disabled.
            return None
        if task.status == "disabled":
            task.consecutive_failures = 0
            task.last_error = None
        task.status = "active"
        # Manual tasks are never auto-scheduled (see create_task).
        task.next_run_at = (
            None if task.schedule_type == "manual"
            else scheduling.compute_next_run(task.cron_expression, task.timezone)
        )
        task.updated_at = utc_now()
        self.db.commit()
        self.db.refresh(task)
        return task

    # ── Due tasks (for scheduler) ──────────────────────────────────

    @staticmethod
    def _is_oneshot_done(task: ScheduledTask) -> bool:
        """True when no more runs are scheduled after the current one
        (one-shot, non-recurring, or max_runs reached). Manual tasks excluded —
        they stay active and are only ever fired via /trigger."""
        if task.schedule_type == "manual":
            return False
        return (
            (task.schedule_type == "once")
            or (not task.recurring)
            or bool(task.max_runs and (task.run_count or 0) >= task.max_runs)
        )

    def request_manual_trigger(self, task: ScheduledTask) -> None:
        """登记一次「立即执行」，留给调度器取走。

        手动触发不能在收到请求的进程里直接跑：API 是多 worker 的，调度器只在 leader
        那一个 worker 里；而路由是同步的，跑在线程池里，那里没有事件循环可以派协程。
        所以请求只落库，执行由调度器接手。

        重复点击幂等——时间戳被覆盖，仍然只排队一次。
        """
        task.manual_trigger_at = utc_now()
        task.updated_at = task.manual_trigger_at
        self.db.commit()

    def finalize_after_run(self, task_id: str) -> None:
        """Mark one-shot / exhausted tasks 'completed' once their run has
        finished. Recurring tasks stay active (admission already moved
        their next_run_at forward). Never overrides an auto-disabled task."""
        task = self.get_task_by_id(task_id)
        if not task or task.status == "disabled":
            return
        if self._is_oneshot_done(task):
            task.status = "completed"
            task.next_run_at = None
            task.updated_at = utc_now()
            self.db.commit()

    # ── Run history ───────────────────────────────────────────────

    def record_run_complete(
        self,
        run_id: str,
        *,
        lease_token: str,
        status: str,
        chat_id: Optional[str] = None,
        result_summary: Optional[str] = None,
        error_message: Optional[str] = None,
        duration_ms: int = 0,
        usage: Optional[Dict] = None,
        commit: bool = True,
    ) -> Optional[ScheduledTaskRun]:
        from .runs import AutomationRunRepository

        return AutomationRunRepository(self.db).complete(
            run_id,
            lease_token=lease_token,
            status=status,
            chat_id=chat_id,
            result_summary=result_summary,
            error_message=error_message,
            duration_ms=duration_ms,
            usage=usage or {},
            commit=commit,
        )

    def get_task_runs(self, task_id: str, user_id: str, limit: int = 10) -> List[ScheduledTaskRun]:
        task = self.get_task(task_id, user_id)
        if not task:
            return []
        return (
            self.db.query(ScheduledTaskRun)
            .filter(ScheduledTaskRun.task_id == task_id)
            .order_by(ScheduledTaskRun.started_at.desc())
            .limit(limit)
            .all()
        )

    # ── Serialization ─────────────────────────────────────────────

    @staticmethod
    def task_to_dict(task: ScheduledTask) -> Dict[str, Any]:
        from features.automation.execution import instance_location, device_identity
        location = (task.extra_data or {}).get("execution_location") or instance_location()
        return {
            **{key: (task.extra_data or {}).get(key) for key in (
                "execution_location", "device_id", "device_name", "project_id",
                "project_name", "project_local_path",
            )},
            "execution_location": location,
            **(device_identity() if location == "local" and not (task.extra_data or {}).get("device_id") else {}),
            "task_id": task.task_id,
            "user_id": task.user_id,
            "task_type": task.task_type,
            "prompt": task.prompt,
            "cron_expression": task.cron_expression,
            "schedule_type": task.schedule_type or "recurring",
            "timezone": task.timezone,
            "enabled_mcp_ids": task.enabled_mcp_ids or [],
            "enabled_skill_ids": task.enabled_skill_ids or [],
            "enabled_kb_ids": task.enabled_kb_ids or [],
            "enabled_agent_ids": task.enabled_agent_ids or [],
            "status": task.status,
            "next_run_at": task.next_run_at.isoformat() if task.next_run_at else None,
            "last_run_at": task.last_run_at.isoformat() if task.last_run_at else None,
            "run_count": task.run_count or 0,
            "max_runs": task.max_runs,
            "consecutive_failures": task.consecutive_failures or 0,
            "max_failures": task.max_failures or 3,
            "last_error": task.last_error,
            "name": task.name,
            "description": task.description,
            "sidebar_activated": bool(task.sidebar_activated),
            # Channel delivery target (for frontend edit backfill): parse the first channel
            # target from delivery_targets. None if absent (= site-internal only).
            **_channel_target_fields(task.extra_data),
            "created_at": task.created_at.isoformat() if task.created_at else None,
            "updated_at": task.updated_at.isoformat() if task.updated_at else None,
        }

    @staticmethod
    def run_to_dict(
        run: ScheduledTaskRun, *, summary_limit: Optional[int] = None
    ) -> Dict[str, Any]:
        """运行记录 → dict。

        ``result_summary`` 存的是**全文**（渠道投递要用完整正文，见 automation_scheduler），
        因此只展示摘要的消费方应传 ``summary_limit`` 自行截断，避免把一整篇报告塞进列表
        响应/模型上下文。不传 = 原样返回全文（供需要完整结果的详情场景使用）。
        """
        return {
            "run_id": run.run_id,
            "task_id": run.task_id,
            "status": run.status,
            "chat_id": run.chat_id,
            "result_summary": truncate_summary(run.result_summary, summary_limit),
            "error_message": run.error_message,
            "started_at": run.started_at.isoformat() if run.started_at else None,
            "completed_at": run.completed_at.isoformat() if run.completed_at else None,
            "duration_ms": run.duration_ms,
            "usage": run.usage or {},
        }
