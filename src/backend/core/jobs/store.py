"""Job Runtime persistence service (jobs, ledger items, call audit)."""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import uuid
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from core.foundation.db.models import Job, JobCall, JobItem
from core.foundation.infra import change_signal
from core.jobs.constants import LIVE
from core.foundation.infra.time import as_utc, utc_now as _utcnow
from sqlalchemy import func
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

logger = logging.getLogger(__name__)

SETTLED_STATUSES = ("done", "not_found")
DEFAULT_BUDGET: Dict[str, int] = {
    "max_calls": 5000, "max_tokens": 20_000_000, "max_seconds": 7200, "concurrency": 8,
}


@dataclass(frozen=True)
class JobSubmission:
    """A script to run as a job, for whom, and within which limits."""

    user_id: str
    chat_id: Optional[str]
    name: str
    script_path: str
    script_text: str
    sandbox_session_id: Optional[str]
    budget: Optional[Dict[str, Any]] = None
    start_params: Optional[Dict[str, Any]] = None


def new_job_id() -> str:
    return f"job_{uuid.uuid4().hex[:16]}"


def mint_token() -> str:
    return secrets.token_urlsafe(32)


def announce_ledger_change(db: Session, job: Job) -> None:
    """Tell the chat's ledger readers once ``db``'s pending change to ``job`` is committed,
    whoever commits it (this service or the caller's transaction)."""
    if not job.chat_id:
        return
    change_signal.announce_on_commit(db, change_signal.job_ledger_key(job.user_id, job.chat_id))


def _same(a: str, b: str) -> bool:
    return hmac.compare_digest(str(a or ""), str(b or ""))


class JobService:
    def __init__(self, db: Session, *, commit: bool = True) -> None:
        self.db = db
        self.autocommit = commit

    def _commit(self):
        if self.autocommit:
            self.db.commit()
        else:
            self.db.flush()

    def create(self, submission: JobSubmission) -> Job:
        limits = (submission.budget or {}).items()
        budget = {**DEFAULT_BUDGET, **{k: int(v) for k, v in limits if isinstance(v, (int, float)) and v > 0}}
        budget["concurrency"] = max(1, min(int(budget["concurrency"]), 16))
        job = Job(
            job_id=new_job_id(), user_id=submission.user_id, chat_id=submission.chat_id or None,
            name=(submission.name or "")[:255], status="pending",
            script_path=submission.script_path, script_text=submission.script_text or "",
            sandbox_session_id=submission.sandbox_session_id, budget=budget,
            usage={"calls": 0, "tokens": 0, "seconds": 0},
            extra_data={"token": mint_token(), "start_params": submission.start_params or {}},
        )
        self.db.add(job)
        announce_ledger_change(self.db, job)
        self._commit()
        self.db.refresh(job)
        return job

    def get(self, job_id: str, *, lock=False) -> Optional[Job]:
        q = self.db.query(Job).filter(Job.job_id == job_id)
        return q.with_for_update().populate_existing().first() if lock else q.first()

    def verify_token(self, job_id: str, token: str, *, lock=False) -> Optional[Job]:
        job = self.get(job_id, lock=lock)
        if job is None or job.status not in LIVE:
            return None
        stored = str((job.extra_data or {}).get("token") or "")
        return job if stored and _same(stored, token) else None

    def mark_running(self, job_id: str) -> None:
        job = self.get(job_id, lock=True)
        if job is None or job.status not in ("pending", "interrupted", "paused"):
            return
        job.status = "running"
        job.started_at = job.started_at or _utcnow()
        announce_ledger_change(self.db, job)
        self._commit()

    def release_running_items(self, job_id: str) -> None:
        """Put items a stopped job was working on back to ``pending``.

        Nothing works on them any more, and only pending and failed items are resumed,
        exported and counted in the reminders."""
        self.db.query(JobItem).filter(
            JobItem.job_id == job_id, JobItem.status == "running",
        ).update({JobItem.status: "pending", JobItem.updated_at: _utcnow()}, synchronize_session=False)

    def finish(self, job_id: str, status: str, *, error: Optional[str] = None) -> None:
        job = self.get(job_id, lock=True)
        if job is None or job.status in ("completed", "failed", "cancelled"):
            return
        self.release_running_items(job_id)
        if status == "completed":
            st = self.stats(job_id)
            if st["total"] > 0 and (st["done"] + st["not_found"] + st["needs_review"]) == 0:
                status = "failed"
                error = error or (
                    f"脚本正常退出，但台账 {st['total']} 项无一产出结果"
                    f"（done=0，failed={st['failed']}，pending={st['pending']}）——判定为失败。"
                    "常见原因：job.map 传的对象取不到台账主键，或 fn 每项都抛异常。"
                    "请查作业日志里的 'job.map' 告警，改完脚本用 "
                    "run_job(action='start', on_conflict='replace') 重跑。"
                )
        job.status = status
        job.error_message = (error or "")[:4000] or None
        job.completed_at = _utcnow()
        meta = dict(job.extra_data or {})
        meta.pop("token", None)
        job.extra_data = meta
        flag_modified(job, "extra_data")
        announce_ledger_change(self.db, job)
        self._commit()

    def set_wake_on_finish(self, job_id: str, value: bool = True) -> None:
        job = self.get(job_id, lock=True)
        if job is None:
            return
        meta = dict(job.extra_data or {})
        params = dict(meta.get("start_params") or {})
        if bool(params.get("wake_on_finish")) is bool(value):
            return
        params["wake_on_finish"] = bool(value)
        meta["start_params"] = params
        job.extra_data = meta
        flag_modified(job, "extra_data")
        self._commit()

    def seed(self, job_id: str, items: List[Dict[str, Any]]) -> Dict[str, int]:
        if not items:
            return {"created": 0, "skipped": 0}
        existing = {r.item_key for r in self.db.query(JobItem.item_key).filter(JobItem.job_id == job_id).all()}
        created = 0
        for it in items:
            key = str(it.get("key") or "").strip()[:128]
            if not key or key in existing:
                continue
            self.db.add(JobItem(job_id=job_id, item_key=key, status="pending", payload=it.get("payload") or {}, attempts=0))
            existing.add(key)
            created += 1
        self._commit()
        return {"created": created, "skipped": len(items) - created}

    def pending(self, job_id: str, *, status: str = "pending", limit: Optional[int] = None) -> List[Dict[str, Any]]:
        q = self.db.query(JobItem).filter(JobItem.job_id == job_id, JobItem.status == status).order_by(JobItem.item_key)
        if limit:
            q = q.limit(int(limit))
        return [
            {
                "key": r.item_key, "payload": r.payload or {}, "status": r.status,
                "attempts": r.attempts or 0, "result": r.result, "review": r.review,
            }
            for r in q.all()
        ]

    def update_item(
        self, job_id: str, item_key: str, *, status: Optional[str] = None,
        result: Optional[Any] = None, review: Optional[Dict[str, Any]] = None,
        error: Optional[str] = None, bump_attempts: bool = False,
    ) -> bool:
        row = self.db.query(JobItem).filter(JobItem.job_id == job_id, JobItem.item_key == str(item_key)[:128]).first()
        if row is None:
            return False
        if status and status != row.status:
            # Items of a running job move all the time and its ledger is re-read every
            # boundary anyway; an item of a job that is not running can unsettle a ledger
            # its readers found settled, so they are told.
            job = self.db.get(Job, job_id)
            if job is not None and job.status not in LIVE:
                announce_ledger_change(self.db, job)
        if status:
            row.status = status
        if result is not None:
            row.result = result
        if review is not None:
            row.review = {**(row.review or {}), **review}
        if error is not None:
            row.error = str(error)[:4000]
        if bump_attempts:
            row.attempts = (row.attempts or 0) + 1
        row.updated_at = _utcnow()
        self._commit()
        return True

    def stats(self, job_id: str) -> Dict[str, int]:
        return self.stats_many([job_id])[job_id]

    def stats_many(self, job_ids: List[str]) -> Dict[str, Dict[str, int]]:
        """``stats()`` of each job, from one grouped query."""
        by_job: Dict[str, Dict[str, int]] = {job_id: {} for job_id in job_ids}
        if job_ids:
            rows = (
                self.db.query(JobItem.job_id, JobItem.status, func.count())
                .filter(JobItem.job_id.in_(job_ids))
                .group_by(JobItem.job_id, JobItem.status)
                .all()
            )
            for job_id, status, count in rows:
                by_job[job_id][status] = int(count)
        return {job_id: _stats(counts) for job_id, counts in by_job.items()}

    def budget_left(self, job_id: str) -> Dict[str, int]:
        job = self.get(job_id)
        return {"calls_left": 0, "tokens_left": 0, "seconds_left": 0} if job is None else self.budget_left_of(job)

    def budget_left_of(self, job: Job) -> Dict[str, int]:
        budget = {**DEFAULT_BUDGET, **(job.budget or {})}
        usage = job.usage or {}
        started = as_utc(job.started_at or job.created_at or _utcnow())
        elapsed = int((_utcnow() - started).total_seconds())
        return {
            "calls_left": max(0, int(budget["max_calls"]) - int(usage.get("calls", 0))),
            "tokens_left": max(0, int(budget["max_tokens"]) - int(usage.get("tokens", 0))),
            "seconds_left": max(0, int(budget["max_seconds"]) - elapsed),
            "concurrency": int(budget.get("concurrency", 8)),
        }

    def add_usage(self, job_id: str, *, calls: int = 0, tokens: int = 0) -> None:
        job = self.get(job_id, lock=True)
        if job is None:
            return
        usage = dict(job.usage or {})
        usage["calls"] = int(usage.get("calls", 0)) + int(calls)
        usage["tokens"] = int(usage.get("tokens", 0)) + int(tokens)
        job.usage = usage
        flag_modified(job, "usage")
        self._commit()

    def record_call(
        self, job_id: str, *, item_key: Optional[str], prompt: str, model: Optional[str],
        duration_ms: int, status: str, tokens: Optional[Dict[str, Any]] = None, error: Optional[str] = None,
    ) -> None:
        seq = self.db.query(func.count(JobCall.call_id)).filter(JobCall.job_id == job_id).scalar() or 0
        self.db.add(JobCall(
            call_id=f"jc_{uuid.uuid4().hex[:16]}", job_id=job_id, item_key=item_key or None,
            seq=int(seq) + 1, prompt_hash=hashlib.sha256((prompt or "").encode("utf-8")).hexdigest()[:64],
            model=(model or "")[:128] or None, tokens=tokens or {}, duration_ms=int(duration_ms),
            status=status, error=(error or "")[:4000] or None,
        ))
        self._commit()


def _stats(out: Dict[str, int]) -> Dict[str, int]:
    total = sum(out.values())
    settled = sum(out.get(s, 0) for s in SETTLED_STATUSES)
    return {
        "total": total,
        "done": out.get("done", 0),
        "pending": out.get("pending", 0),
        "failed": out.get("failed", 0),
        "not_found": out.get("not_found", 0),
        "needs_review": out.get("needs_review", 0),
        "running": out.get("running", 0),
        "settled": settled,
        "remaining": total - settled,
    }
