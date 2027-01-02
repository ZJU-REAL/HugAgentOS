"""Short, locked job transactions. Never retain a DB connection across sandbox I/O."""

import uuid
from datetime import datetime, timedelta, timezone

from core.foundation.db.engine import SessionLocal
from core.foundation.db.models import Job
from core.foundation.infra.time import as_utc
from core.jobs.constants import LEASE_SECONDS, LIVE
from core.jobs.store import JobService, announce_ledger_change, mint_token
from sqlalchemy.orm.attributes import flag_modified

OWNER = uuid.uuid4().hex


def now():
    return datetime.now(timezone.utc)


def _lease_until(seconds=LEASE_SECONDS):
    return (now() + timedelta(seconds=seconds)).isoformat()


def _store_execution(row, meta, execution):
    meta["execution"] = execution
    row.extra_data = meta
    flag_modified(row, "extra_data")


def locked(db, jid):
    return db.query(Job).filter(Job.job_id == jid).with_for_update().populate_existing().first()


def snapshot(jid):
    with SessionLocal() as db:
        svc = JobService(db)
        job = svc.get(jid)
        if job is None:
            raise ValueError("job 不存在")
        return dict(
            job_id=jid,
            user_id=job.user_id,
            chat_id=job.chat_id,
            session_id=job.sandbox_session_id,
            status=job.status,
            name=job.name,
            script=job.script_text,
            budget=dict(job.budget or {}),
            usage=dict(job.usage or {}),
            meta=dict(job.extra_data or {}),
            created_at=job.created_at,
            error=job.error_message,
            stats=svc.stats(jid),
            budget_left=svc.budget_left_of(job),
        )


def watched(jid):
    """What the monitor checks every tick; script, ledger counts and budget come from
    :func:`snapshot` when there is something to report."""
    with SessionLocal() as db:
        row = (
            db.query(
                Job.status,
                Job.name,
                Job.chat_id,
                Job.budget,
                Job.extra_data,
                Job.sandbox_session_id.label("session_id"),
            )
            .filter(Job.job_id == jid)
            .first()
        )
        if row is None:
            raise ValueError("job 不存在")
        return dict(
            status=row.status,
            name=row.name,
            chat_id=row.chat_id,
            session_id=row.session_id,
            budget=dict(row.budget or {}),
            meta=dict(row.extra_data or {}),
        )


def save_execution(jid, attempt, *, require_owner=True, renew_lease=False, **changes):
    with SessionLocal() as db:
        row = locked(db, jid)
        if row is None:
            return False
        meta = dict(row.extra_data or {})
        execution = dict(meta.get("execution") or {})
        if execution.get("attempt_id") != attempt or (
            require_owner and execution.get("owner") != OWNER
        ):
            return False
        execution.update(changes)
        if renew_lease:  # counted from here: waiting for the row lock must not shorten it
            execution["lease_until"] = _lease_until()
        _store_execution(row, meta, execution)
        db.commit()
        return True


def begin_attempt(jid, user_id, *, resume=False):
    with SessionLocal() as db:
        row = locked(db, jid)
        if row is None or row.user_id != user_id:
            raise ValueError("job 不存在或无权访问")
        meta = dict(row.extra_data or {})
        old = dict(meta.get("execution") or {})
        if resume and row.status in LIVE:
            raise ValueError("作业仍在运行或启动中，请先取消，不能重复续跑")
        if resume and old.get("phase") not in ("exited", "not_started"):
            raise ValueError("原执行实例尚未确认退出，禁止重复续跑；请先取消并确认原进程停止")
        if resume:
            JobService(db, commit=False).release_running_items(jid)  # left by an earlier version
            row.status = "pending"
            row.started_at = None
            row.completed_at = None
            row.error_message = None
            meta["token"] = mint_token()
            meta.pop("woken_at", None)
        attempt = uuid.uuid4().hex
        execution = {
            "attempt_id": attempt,
            "phase": "preparing",
            "owner": OWNER,
            "lease_until": _lease_until(180),
            "started_at": now().isoformat(),
        }
        _store_execution(row, meta, execution)
        if resume:  # back to pending: a ledger found settled is not any more
            announce_ledger_change(db, row)
        db.commit()
        return attempt


def finish(jid, attempt, status, error="", *, require_owner=True):
    with SessionLocal() as db:
        row = locked(db, jid)
        if row is None or (row.extra_data or {}).get("execution", {}).get("attempt_id") != attempt:
            return
        if require_owner and row.extra_data["execution"].get("owner") != OWNER:
            return
        JobService(db).finish(jid, status, error=error)


def renew(jid, attempt):
    return save_execution(jid, attempt, renew_lease=True)


def claim_expired():
    """A new worker must not interrupt a live owner during rolling startup."""
    claimed = []
    with SessionLocal() as db:
        rows = db.query(Job).filter(Job.status.in_(LIVE)).with_for_update(skip_locked=True).all()
        for row in rows:
            meta = dict(row.extra_data or {})
            execution = dict(meta.get("execution") or {})
            deadline = execution.get("lease_until")
            if deadline and datetime.fromisoformat(deadline) > now():
                continue
            last = row.updated_at or row.created_at
            if not execution and last:
                grace = 300 if row.status == "pending" else 900
                if (now() - as_utc(last)).total_seconds() < grace:
                    continue
            # No process handle is ever fabricated for legacy detached jobs.
            if not execution:
                execution = {"attempt_id": uuid.uuid4().hex, "phase": "unknown"}
            execution.update(owner=OWNER, lease_until=_lease_until())
            _store_execution(row, meta, execution)
            claimed.append(row.job_id)
        db.commit()
    return claimed


def take_control(jid, attempt):
    """Cancellation explicitly transfers control after callback rights are revoked."""
    return save_execution(
        jid, attempt, require_owner=False, owner=OWNER, lease_until=_lease_until()
    )
