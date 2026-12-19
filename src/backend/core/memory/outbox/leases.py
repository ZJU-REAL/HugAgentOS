"""Durable memory outbox: claims, lease renewal and release."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from core.db.models import MemoryOutbox
from core.db.threads import run_db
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


def _claim_next(worker_id: str) -> Optional[str]:
    now = common._utcnow()
    with common.SessionLocal() as db:
        (
            db.query(MemoryOutbox)
            .filter(
                MemoryOutbox.status == "processing",
                MemoryOutbox.lease_expires_at.isnot(None),
                MemoryOutbox.lease_expires_at <= now,
            )
            .update(_release_values(now, "worker lease expired"), synchronize_session=False)
        )
        query = (
            db.query(MemoryOutbox)
            .filter(_claimable_filter(now))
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
        return row.id if affected else None


def _claim_specific(job_id: str, worker_id: str) -> bool:
    now = common._utcnow()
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
    now = common._utcnow()
    with common.SessionLocal() as db:
        affected = (
            db.query(MemoryOutbox)
            .filter_by(id=job_id, status="processing", lease_owner=worker_id)
            .update({"lease_expires_at": _lease_until(now), "updated_at": now}, synchronize_session=False)
        )
        db.commit()
        return bool(affected)


def _release_worker_leases(worker_id: str) -> int:
    """Make clean-shutdown work immediately recoverable by another process."""
    now = common._utcnow()
    with common.SessionLocal() as db:
        affected = (
            db.query(MemoryOutbox)
            .filter_by(status="processing", lease_owner=worker_id)
            .update(_release_values(now, "worker stopped before acknowledgement"), synchronize_session=False)
        )
        db.commit()
        return int(affected or 0)


def _defer_claim(job_id: str, worker_id: str, retry_at: datetime) -> None:
    now = common._utcnow()
    if retry_at.tzinfo is None:
        retry_at = retry_at.replace(tzinfo=timezone.utc)
    retry_at = max(retry_at, now + timedelta(milliseconds=100))
    with common.SessionLocal() as db:
        row = db.query(MemoryOutbox).filter_by(id=job_id, status="processing", lease_owner=worker_id).first()
        if row is None:
            return
        row.status = "retry"
        row.attempts = max(0, int(row.attempts or 1) - 1)
        row.lease_owner = None
        row.lease_expires_at = None
        row.next_attempt_at = retry_at
        row.last_error = "waiting for an older L2 effect in this scope"
        row.updated_at = now
        db.commit()


def _owns_lease(job_id: str, worker_id: str) -> bool:
    with common.SessionLocal() as db:
        return (
            db.query(MemoryOutbox.id)
            .filter_by(id=job_id, status="processing", lease_owner=worker_id)
            .first()
            is not None
        )


async def _lease_heartbeat(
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
