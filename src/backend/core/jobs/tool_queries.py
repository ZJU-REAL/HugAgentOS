"""Database reads behind the run_job tool; each takes the caller's session."""

from __future__ import annotations

from typing import Any, Dict

from core.foundation.db.models import Job
from core.jobs.constants import LIVE
from core.jobs.store import JobService


def resolve_job(db, job_id: str, user_id: str, chat_id: str):
    """Return ``(job_id, None)`` for an owned job, else ``(None, error payload)``."""
    svc = JobService(db)
    resolved = svc.get(job_id)
    if (resolved is None or resolved.user_id != user_id) and not job_id.startswith("job_"):
        cand = svc.get(f"job_{job_id}")
        if cand is not None and cand.user_id == user_id:
            resolved, job_id = cand, f"job_{job_id}"
    if resolved is not None and resolved.user_id == user_id:
        return job_id, None
    rows = (
        db.query(Job)
        .filter(Job.user_id == user_id, Job.chat_id == chat_id)
        .order_by(Job.created_at.desc())
        .limit(5)
        .all()
    )
    return None, {
        "ok": False,
        "error": f"job 不存在或无权访问: {job_id}",
        "jobs_in_this_chat": [
            {"job_id": r.job_id, "name": r.name, "status": r.status, "stats": svc.stats(r.job_id)}
            for r in rows
        ],
        "hint": "用上面列表里的完整 job_id 重试（注意 job_ 前缀）；"
        "已经跑完的作业**不要重跑**，直接 export 取结果。",
    }


def job_status(db, job_id: str, user_id: str) -> Dict[str, Any]:
    svc = JobService(db)
    job = svc.get(job_id)
    if job is None or job.user_id != user_id:
        return {"ok": False, "error": "job 不存在或无权访问"}
    return {
        "ok": True,
        "job_id": job_id,
        "status": job.status,
        "stats": svc.stats(job_id),
        "usage": dict(job.usage or {}),
        "budget_left": svc.budget_left(job_id),
        "error": job.error_message,
    }


def ledger_rows(db, job_id: str, user_id: str, status: str) -> Dict[str, Any]:
    svc = JobService(db)
    job = svc.get(job_id)
    if job is None or job.user_id != user_id:
        return {"ok": False, "error": "job 不存在或无权访问"}
    wanted = [s.strip() for s in (status or "").split(",") if s.strip()] or [
        "done",
        "not_found",
        "failed",
        "needs_review",
        "pending",
    ]
    rows = []
    for st in wanted:
        rows.extend(svc.pending(job_id, status=st))
    return {"rows": rows, "stats": svc.stats(job_id)}


def live_job(db, chat_id: str) -> tuple[str, str]:
    """``(job_id, name)`` of the chat's newest unfinished job, else empty strings."""
    # 字段必须在 session 内取出：出了 with 块 ORM 实例就 detached，再读属性会炸
    live = (
        db.query(Job)
        .filter(Job.chat_id == chat_id, Job.status.in_(LIVE))
        .order_by(Job.created_at.desc())
        .first()
    )
    return (live.job_id, live.name or "未命名") if live is not None else ("", "")


def finished_job(db, job_id: str) -> tuple[Dict[str, int], Dict[str, Any]]:
    svc = JobService(db)
    job = svc.get(job_id)
    return svc.stats(job_id), (dict(job.usage or {}) if job else {})


def job_stats(db, job_id: str) -> Dict[str, int]:
    return JobService(db).stats(job_id)
