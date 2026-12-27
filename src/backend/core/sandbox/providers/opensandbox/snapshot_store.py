"""Snapshot persistence: restore points, in-flight snapshot jobs and lifecycle states."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Optional

from core.sandbox.constants import SNAPSHOT_JOB_CREATING, SNAPSHOT_JOB_FAILED


def _get_db_session_local():
    from core.db.engine import SessionLocal

    return SessionLocal


def _get_snapshot_model():
    from core.db.models import ChatSandboxSnapshot

    return ChatSandboxSnapshot


def _get_job_model():
    from core.db.models import ChatSandboxSnapshotJob

    return ChatSandboxSnapshotJob


def _get_deletion_model():
    from core.db.models import SandboxSnapshotDeletion

    return SandboxSnapshotDeletion


@dataclass(frozen=True)
class SnapshotJob:
    chat_id: str
    sandbox_id: str
    snapshot_id: Optional[str]
    state: str
    started_at: datetime
    failures: int
    retry_after: Optional[datetime]

    def may_retry(self, now: datetime) -> bool:
        return self.state == SNAPSHOT_JOB_FAILED and (self.retry_after is None or self.retry_after <= now)


def _as_job(row) -> SnapshotJob:
    return SnapshotJob(
        chat_id=row.chat_id, sandbox_id=row.sandbox_id, snapshot_id=row.snapshot_id,
        state=row.state, started_at=row.started_at, failures=row.failures or 0,
        retry_after=row.retry_after,
    )


def _queue_deletion(db, snapshot_id: str, chat_id: str, reason: str) -> None:
    Deletion = _get_deletion_model()
    if db.get(Deletion, snapshot_id) is None:
        db.add(Deletion(snapshot_id=snapshot_id, chat_id=chat_id, reason=reason[:200]))


def get_job(chat_id: str) -> Optional[SnapshotJob]:
    with _get_db_session_local()() as db:
        row = db.get(_get_job_model(), chat_id)
        return _as_job(row) if row is not None else None


def load_jobs() -> dict[str, SnapshotJob]:
    with _get_db_session_local()() as db:
        return {row.chat_id: _as_job(row) for row in db.query(_get_job_model()).all()}


def record_creating(
    chat_id: str, *, sandbox_id: str, snapshot_id: str, started_at: datetime, failures: int,
) -> None:
    """Record a controller-accepted snapshot attempt."""
    Job = _get_job_model()
    with _get_db_session_local()() as db:
        row = db.get(Job, chat_id)
        if row is None:
            row = Job(chat_id=chat_id)
            db.add(row)
        elif row.state == SNAPSHOT_JOB_CREATING:
            _queue_deletion(db, snapshot_id, chat_id, "superseded start")
            db.commit()
            return
        row.sandbox_id, row.snapshot_id, row.state = sandbox_id, snapshot_id, SNAPSHOT_JOB_CREATING
        row.started_at, row.failures, row.retry_after, row.last_error = started_at, failures, None, None
        db.commit()


def record_failure(
    chat_id: str,
    *,
    sandbox_id: str,
    attempt_snapshot_id: Optional[str],
    remote_left: bool,
    started_at: datetime,
    error: str,
    retry_after: Callable[[int], datetime],
) -> None:
    """Back the chat off after a failed attempt, optionally queueing remote deletion."""
    Job = _get_job_model()
    with _get_db_session_local()() as db:
        row = db.get(Job, chat_id)
        if row is None:
            pointer = db.get(_get_snapshot_model(), chat_id) if attempt_snapshot_id else None
            if pointer is not None and pointer.snapshot_id == attempt_snapshot_id:
                return  # another process promoted it meanwhile: it is the restore point now
            row = Job(chat_id=chat_id, failures=0)
            db.add(row)
        elif row.snapshot_id != attempt_snapshot_id:
            return
        if remote_left and attempt_snapshot_id:
            _queue_deletion(db, attempt_snapshot_id, chat_id, error)
        row.sandbox_id, row.snapshot_id, row.state = sandbox_id, None, SNAPSHOT_JOB_FAILED
        row.started_at = started_at
        row.failures = (row.failures or 0) + 1
        row.retry_after = retry_after(row.failures)
        row.last_error = error[:500]
        db.commit()


def discard_job(chat_id: str, snapshot_id: str, reason: str) -> None:
    """Drop an outdated job and queue its snapshot for remote deletion."""
    with _get_db_session_local()() as db:
        row = db.get(_get_job_model(), chat_id)
        if row is None or row.snapshot_id != snapshot_id:
            return
        _queue_deletion(db, snapshot_id, chat_id, reason)
        db.delete(row)
        db.commit()


def forget_job(chat_id: str) -> None:
    Job = _get_job_model()
    with _get_db_session_local()() as db:
        db.query(Job).filter(Job.chat_id == chat_id).delete()
        db.commit()


def promote_job(chat_id: str, snapshot_id: str, *, expires_at: datetime) -> Optional[str]:
    """Promote a Ready snapshot to the chat's restore point and queue any replaced one."""
    Job, Pointer = _get_job_model(), _get_snapshot_model()
    with _get_db_session_local()() as db:
        job = db.get(Job, chat_id)
        if job is None or job.snapshot_id != snapshot_id:
            raise LookupError(f"snapshot job {chat_id}/{snapshot_id} is gone")
        pointer = db.get(Pointer, chat_id)
        old_snapshot_id = pointer.snapshot_id if pointer is not None else None
        if pointer is None:
            pointer = Pointer(chat_id=chat_id)
            db.add(pointer)
        pointer.snapshot_id, pointer.sandbox_id = snapshot_id, job.sandbox_id
        pointer.created_at, pointer.expires_at = datetime.now(timezone.utc), expires_at
        if old_snapshot_id == snapshot_id:
            old_snapshot_id = None
        if old_snapshot_id:
            _queue_deletion(db, old_snapshot_id, chat_id, "replaced restore point")
        db.delete(job)
        db.commit()
        return old_snapshot_id


def load_deletions(limit: int) -> list[str]:
    Deletion = _get_deletion_model()
    with _get_db_session_local()() as db:
        rows = db.query(Deletion).order_by(Deletion.attempts, Deletion.queued_at).limit(limit)
        return [row.snapshot_id for row in rows]


def deletion_done(snapshot_id: str) -> None:
    Deletion = _get_deletion_model()
    with _get_db_session_local()() as db:
        db.query(Deletion).filter(Deletion.snapshot_id == snapshot_id).delete()
        db.commit()


def deletion_failed(snapshot_id: str, error: str) -> int:
    with _get_db_session_local()() as db:
        row = db.get(_get_deletion_model(), snapshot_id)
        if row is None:
            return 0
        row.attempts = (row.attempts or 0) + 1
        row.last_error = error[:500]
        db.commit()
        return row.attempts
