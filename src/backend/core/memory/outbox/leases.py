"""Durable memory outbox: claims, lease renewal and release."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Any, Collection, Optional

from core.foundation.db.models import MemoryOutbox
from core.foundation.db.threads import run_db
from core.foundation.infra.time import as_utc, utc_now
from core.memory.outbox import common
from sqlalchemy import and_, or_

logger = logging.getLogger(__name__)


def _lease_until(now: datetime) -> datetime:
    return now + timedelta(seconds=max(1, common.settings.memory.outbox_lease_s))


def _claimable_filter(now: datetime):
    due = or_(MemoryOutbox.next_attempt_at.is_(None), MemoryOutbox.next_attempt_at <= now)
    return or_(MemoryOutbox.status == "pending", and_(MemoryOutbox.status == "retry", due))


def _release_values(now: datetime, last_error: str) -> dict[str, Any]:
    return {
        "status": "retry",
        "lease_owner": None,
        "lease_expires_at": None,
        "next_attempt_at": now,
        "last_error": last_error,
        "updated_at": now,
    }


def _claim_values(worker_id: str, attempts: Any, now: datetime) -> dict[str, Any]:
    return {
        "status": "processing",
        "attempts": attempts,
        "lease_owner": worker_id,
        "lease_expires_at": _lease_until(now),
        "updated_at": now,
    }


def claim_next(worker_id: str, busy_users: Collection[str] = ()) -> Optional[tuple[str, str]]:
    """Claim the oldest due job of a user not in ``busy_users``: its id and that user."""
    now = utc_now()
    with common.SessionLocal() as db:
        expired = db.query(MemoryOutbox.id).filter(
            MemoryOutbox.status == "processing", MemoryOutbox.lease_expires_at <= now
        )
        # Asked first: an UPDATE takes SQLite's only write lock, and an idle worker polls all day.
        if expired.first() is not None:
            expired.update(
                _release_values(now, "worker lease expired"), synchronize_session=False
            )
        user_id = MemoryOutbox.payload_json["ctx"]["user_id"].as_string()
        due = _claimable_filter(now)
        if busy_users:
            due = and_(due, or_(user_id.is_(None), user_id.notin_(busy_users)))
        query = (
            db.query(MemoryOutbox.id, MemoryOutbox.status, MemoryOutbox.attempts, user_id.label("user_id"))
            .filter(due)
            .order_by(MemoryOutbox.created_at.asc(), MemoryOutbox.id.asc())
        )
        if db.bind is not None and db.bind.dialect.name == "postgresql":
            query = query.with_for_update(skip_locked=True)
        row = query.first()
        if row is None:
            db.commit()
            return None
        affected = (
            db.query(MemoryOutbox)
            .filter(MemoryOutbox.id == row.id, MemoryOutbox.status == row.status)
            .update(_claim_values(worker_id, int(row.attempts or 0) + 1, now), synchronize_session=False)
        )
        db.commit()
        return (row.id, row.user_id or "") if affected else None


def claim_specific(job_id: str, worker_id: str) -> bool:
    now = utc_now()
    with common.SessionLocal() as db:
        affected = (
            db.query(MemoryOutbox)
            .filter(MemoryOutbox.id == job_id, _claimable_filter(now))
            .update(_claim_values(worker_id, MemoryOutbox.attempts + 1, now), synchronize_session=False)
        )
        db.commit()
        return bool(affected)


def get_outbox_job(job_id: str) -> Optional[dict[str, Any]]:
    with common.SessionLocal() as db:
        row = db.get(MemoryOutbox, job_id)
        if row is None:
            return None
        return {"id": row.id, "status": row.status, "result": row.result_json, "error": row.last_error}


def _renew_lease(job_id: str, worker_id: str) -> bool:
    now = utc_now()
    with common.SessionLocal() as db:
        affected = (
            db.query(MemoryOutbox)
            .filter_by(id=job_id, status="processing", lease_owner=worker_id)
            .update({"lease_expires_at": _lease_until(now), "updated_at": now}, synchronize_session=False)
        )
        db.commit()
        return bool(affected)


def release_worker_leases(worker_id: str) -> int:
    """Make clean-shutdown work immediately recoverable by another process."""
    now = utc_now()
    with common.SessionLocal() as db:
        affected = (
            db.query(MemoryOutbox)
            .filter_by(status="processing", lease_owner=worker_id)
            .update(_release_values(now, "worker stopped before acknowledgement"), synchronize_session=False)
        )
        db.commit()
        return int(affected or 0)


def defer_claim(job_id: str, worker_id: str, retry_at: datetime, reason: str) -> None:
    now = utc_now()
    retry_at = max(as_utc(retry_at), now + timedelta(milliseconds=100))
    with common.SessionLocal() as db:
        row = db.query(MemoryOutbox).filter_by(id=job_id, status="processing", lease_owner=worker_id).first()
        if row is None:
            return
        row.status = "retry"
        row.attempts = max(0, int(row.attempts or 1) - 1)
        row.lease_owner = None
        row.lease_expires_at = None
        row.next_attempt_at = retry_at
        row.last_error = reason
        row.updated_at = now
        db.commit()


def leased_job(job_id: str, worker_id: str) -> Optional[MemoryOutbox]:
    """The job, detached, while this worker still holds it."""
    with common.SessionLocal() as db:
        row = (
            db.query(MemoryOutbox)
            .filter_by(id=job_id, status="processing", lease_owner=worker_id)
            .first()
        )
        if row is not None:
            db.expunge(row)
        return row


async def lease_heartbeat(
    job_id: str, worker_id: str, lease_lost: asyncio.Event, owner_task: asyncio.Task
) -> None:
    interval = max(0.5, common.settings.memory.outbox_lease_s / 3)
    while True:
        await asyncio.sleep(interval)
        try:
            renewed = await run_db(_renew_lease, job_id, worker_id)
        except Exception:
            logger.exception("[memory_outbox] lease renewal failed id=%s", job_id)
            renewed = False
        if not renewed:
            lease_lost.set()
            owner_task.cancel()
            return
