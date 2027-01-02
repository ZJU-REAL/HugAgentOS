"""Past results of the scheduled task that a conversation is executing."""
from typing import Any, Optional

import pytz
from sqlalchemy import or_

from core.foundation.db import engine as db_engine
from core.foundation.db.models import ChatSession
from features.automation.constants import SUMMARY_LIMIT_BRIEF
from features.automation.models import ScheduledTask, ScheduledTaskRun
from features.automation.service import AutomationService, truncate_summary

DEFAULT_LIMIT = 30
MAX_LIMIT = 100


def _current_task(db, user_id: str, session: Optional[ChatSession]) -> Optional[ScheduledTask]:
    if session is None or session.user_id != user_id or session.deleted_at is not None:
        return None
    task_id = (session.extra_data or {}).get("automation_task_id")
    return AutomationService(db).get_task(task_id, user_id) if task_id else None


def list_task_history(*, user_id: str, chat_id: str, limit: Optional[int] = DEFAULT_LIMIT, keyword: Optional[str] = "") -> dict[str, Any]:
    from integrations.channels.markdown import strip_citation_markers
    try:
        limit = DEFAULT_LIMIT if limit is None else max(1, min(int(limit), MAX_LIMIT))
    except (TypeError, ValueError):
        return {"ok": False, "error": f"limit 必须是 1–{MAX_LIMIT} 的整数"}

    with db_engine.SessionLocal() as db:
        task = _current_task(db, user_id, db.get(ChatSession, chat_id))
        if task is None:
            return {"ok": False, "error": "当前会话不属于定时任务，或任务已删除"}
        runs = db.query(ScheduledTaskRun).filter(
            ScheduledTaskRun.task_id == task.task_id, ScheduledTaskRun.status == "success",
            or_(ScheduledTaskRun.chat_id.is_(None), ScheduledTaskRun.chat_id != chat_id),
        )
        kw = str(keyword or "").strip()
        if kw:
            runs = runs.filter(ScheduledTaskRun.result_summary.icontains(kw, autoescape=True))
        total = runs.count()
        newest = runs.order_by(ScheduledTaskRun.started_at.desc(), ScheduledTaskRun.run_id.desc()).limit(limit)
        zone = pytz.timezone(task.timezone)
        return {
            "ok": True, "total": total,
            "runs": [
                {
                    "date": run.started_at.astimezone(zone).date().isoformat(),
                    "result": truncate_summary(strip_citation_markers(run.result_summary).strip(), SUMMARY_LIMIT_BRIEF),
                    "chat_id": run.chat_id,
                }
                for run in newest
            ],
        }
