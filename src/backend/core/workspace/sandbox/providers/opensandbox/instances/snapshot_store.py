"""Snapshot persistence: restore points, in-flight snapshot jobs and lifecycle states."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

import core.foundation.db.engine as db_engine
from core.foundation.db.models import (
    ChatSandboxSnapshot,
    ChatSandboxSnapshotJob,
    SandboxSnapshotDeletion,
)
from core.workspace.sandbox.constants import SNAPSHOT_JOB_CREATING, SNAPSHOT_JOB_FAILED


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


def _pointer(db, chat_id: str, snapshot_id: str):
    return db.query(ChatSandboxSnapshot).filter(
        ChatSandboxSnapshot.chat_id == chat_id, ChatSandboxSnapshot.snapshot_id == snapshot_id
    )


def restore_point(chat_id: str) -> Optional[str]:
    """The chat's unexpired snapshot, if it has one."""
    with db_engine.SessionLocal() as db:
        row = db.get(ChatSandboxSnapshot, chat_id)
        return row.snapshot_id if row and row.expires_at > datetime.now(timezone.utc) else None


def retire_restore_point(chat_id: str, snapshot_id: str) -> None:
    """Let a restored snapshot expire within the hour; collection retries until it is unreferenced."""
    with db_engine.SessionLocal() as db:
        _pointer(db, chat_id, snapshot_id).update(
            {ChatSandboxSnapshot.expires_at: datetime.now(timezone.utc) + timedelta(hours=1)}
        )
        db.commit()


def forget_restore_point(chat_id: str, snapshot_id: str) -> None:
    """Drop the row, unless the chat has moved to another snapshot meanwhile."""
    with db_engine.SessionLocal() as db:
        _pointer(db, chat_id, snapshot_id).delete()
        db.commit()


def expired_restore_points() -> list[tuple[str, str]]:
    """``(chat_id, snapshot_id)`` of every restore point past its retention."""
    with db_engine.SessionLocal() as db:
        rows = db.query(ChatSandboxSnapshot.chat_id, ChatSandboxSnapshot.snapshot_id).filter(
            ChatSandboxSnapshot.expires_at < datetime.now(timezone.utc)
        )
        return [tuple(row) for row in rows]


def _queue_deletion(db, snapshot_id: str, chat_id: str, reason: str) -> None:
    if db.get(SandboxSnapshotDeletion, snapshot_id) is None:
        db.add(SandboxSnapshotDeletion(snapshot_id=snapshot_id, chat_id=chat_id, reason=reason[:200]))


def get_job(chat_id: str) -> Optional[SnapshotJob]:
    with db_engine.SessionLocal() as db:
        row = db.get(ChatSandboxSnapshotJob, chat_id)
        return _as_job(row) if row is not None else None


def load_jobs() -> dict[str, SnapshotJob]:
    with db_engine.SessionLocal() as db:
        return {row.chat_id: _as_job(row) for row in db.query(ChatSandboxSnapshotJob).all()}


def record_creating(
    chat_id: str, *, sandbox_id: str, snapshot_id: str, started_at: datetime, failures: int,
) -> None:
    """Record a controller-accepted snapshot attempt."""
    with db_engine.SessionLocal() as db:
        row = db.get(ChatSandboxSnapshotJob, chat_id)
        if row is None:
            row = ChatSandboxSnapshotJob(chat_id=chat_id)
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
    with db_engine.SessionLocal() as db:
        row = db.get(ChatSandboxSnapshotJob, chat_id)
        if row is None:
            pointer = db.get(ChatSandboxSnapshot, chat_id) if attempt_snapshot_id else None
            if pointer is not None and pointer.snapshot_id == attempt_snapshot_id:
                return  # another process promoted it meanwhile: it is the restore point now
            row = ChatSandboxSnapshotJob(chat_id=chat_id, failures=0)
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
    with db_engine.SessionLocal() as db:
        row = db.get(ChatSandboxSnapshotJob, chat_id)
        if row is None or row.snapshot_id != snapshot_id:
            return
        _queue_deletion(db, snapshot_id, chat_id, reason)
        db.delete(row)
        db.commit()


def forget_job(chat_id: str) -> None:
    with db_engine.SessionLocal() as db:
        db.query(ChatSandboxSnapshotJob).filter(ChatSandboxSnapshotJob.chat_id == chat_id).delete()
        db.commit()


def promote_job(chat_id: str, snapshot_id: str, *, expires_at: datetime) -> Optional[str]:
    """Promote a Ready snapshot to the chat's restore point and queue any replaced one."""
    with db_engine.SessionLocal() as db:
        job = db.get(ChatSandboxSnapshotJob, chat_id)
        if job is None or job.snapshot_id != snapshot_id:
            raise LookupError(f"snapshot job {chat_id}/{snapshot_id} is gone")
        pointer = db.get(ChatSandboxSnapshot, chat_id)
        old_snapshot_id = pointer.snapshot_id if pointer is not None else None
        if pointer is None:
            pointer = ChatSandboxSnapshot(chat_id=chat_id)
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
    with db_engine.SessionLocal() as db:
        rows = db.query(SandboxSnapshotDeletion).order_by(SandboxSnapshotDeletion.attempts, SandboxSnapshotDeletion.queued_at).limit(limit)
        return [row.snapshot_id for row in rows]


def deletion_done(snapshot_id: str) -> None:
    with db_engine.SessionLocal() as db:
        db.query(SandboxSnapshotDeletion).filter(SandboxSnapshotDeletion.snapshot_id == snapshot_id).delete()
        db.commit()


def deletion_failed(snapshot_id: str, error: str) -> int:
    with db_engine.SessionLocal() as db:
        row = db.get(SandboxSnapshotDeletion, snapshot_id)
        if row is None:
            return 0
        row.attempts = (row.attempts or 0) + 1
        row.last_error = error[:500]
        db.commit()
        return row.attempts
