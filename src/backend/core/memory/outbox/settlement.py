"""Durable memory outbox: transactional acknowledgement and settlement."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Optional

from core.db.models import MemoryOutbox

from core.memory.outbox import common
from core.memory.constants import OUTBOX_TERMINAL_STATUSES

logger = logging.getLogger(__name__)


def _lock_pipeline_row(db, message_id: str) -> Optional[MemoryOutbox]:
    query = (
        db.query(MemoryOutbox)
        .filter_by(message_id=message_id, job_kind="pipeline")
        .order_by(MemoryOutbox.created_at.asc(), MemoryOutbox.id.asc())
    )
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        query = query.with_for_update()
    return query.first()


def _enqueue_settlement_if_ready(db, message_id: str, now: datetime) -> Optional[str]:
    """Insert settlement in the same transaction as the final effect ack."""

    if _lock_pipeline_row(db, message_id) is None:
        return None
    db.flush()
    effect_rows = (
        db.query(MemoryOutbox.status)
        .filter(
            MemoryOutbox.message_id == message_id,
            MemoryOutbox.job_kind != "settlement",
        )
        .all()
    )
    if not effect_rows or any(status not in OUTBOX_TERMINAL_STATUSES for (status,) in effect_rows):
        return None
    candidate_hash = common._settlement_hash(message_id)
    existing = (
        db.query(MemoryOutbox.id)
        .filter_by(
            message_id=message_id,
            layer="settlement",
            candidate_hash=candidate_hash,
        )
        .first()
    )
    if existing is not None:
        return str(existing[0])
    row_id = f"mout_settle_{candidate_hash[:24]}"
    db.add(
        MemoryOutbox(
            id=row_id,
            message_id=message_id,
            job_kind="settlement",
            layer="settlement",
            candidate_hash=candidate_hash,
            payload_json={"message_id": message_id},
            status="pending",
            next_attempt_at=now,
        )
    )
    return row_id


def _finish_success(job_id: str, worker_id: str, result: Any) -> Optional[str]:
    now = common._utcnow()
    with common.SessionLocal() as db:
        row = db.get(MemoryOutbox, job_id)
        if row is None or row.status != "processing" or row.lease_owner != worker_id:
            return None
        message_id = str(row.message_id)
        _lock_pipeline_row(db, message_id)
        affected = (
            db.query(MemoryOutbox)
            .filter_by(id=job_id, status="processing", lease_owner=worker_id)
            .update(
                {
                    "status": "succeeded",
                    "result_json": result,
                    "lease_owner": None,
                    "lease_expires_at": None,
                    "last_error": None,
                    "completed_at": now,
                    "updated_at": now,
                },
                synchronize_session=False,
            )
        )
        if affected:
            if row.job_kind == "settlement":
                from core.memory.settlement_port import memory_settlement
                summary = result.get("summary") if isinstance(result, dict) else None
                memory_settlement().write_summary(db, message_id, summary)
            _enqueue_settlement_if_ready(db, message_id, now)
        db.commit()
    if affected:
        return message_id
    return None


def _finish_failure(job_id: str, worker_id: str, error: Exception) -> Optional[str]:
    now = common._utcnow()
    with common.SessionLocal() as db:
        row = db.get(MemoryOutbox, job_id)
        if row is None or row.status != "processing" or row.lease_owner != worker_id:
            return None
        message_id = str(row.message_id)
        _lock_pipeline_row(db, message_id)
        quarantined = int(row.attempts or 0) >= common.settings.memory.outbox_max_attempts
        delay = common.settings.memory.outbox_retry_base_s * (
            2 ** max(0, int(row.attempts or 1) - 1)
        )
        row.status = "quarantined" if quarantined else "retry"
        row.next_attempt_at = None if quarantined else now + timedelta(seconds=delay)
        row.lease_owner = None
        row.lease_expires_at = None
        row.last_error = str(error)[:2000]
        row.updated_at = now
        row.completed_at = now if quarantined else None
        if quarantined:
            _enqueue_settlement_if_ready(db, message_id, now)
        db.commit()
    return message_id


def _unsettled_terminal_message_ids(db) -> list[str]:
    """Messages whose effects are all terminal but that lack a settlement row.

    One set-based query: the settlement row itself is the completion marker, so
    once history is repaired this returns nothing and startup does no per-message
    work.
    """
    from sqlalchemy import and_, exists
    from sqlalchemy.orm import aliased

    settlement = aliased(MemoryOutbox)
    effect = aliased(MemoryOutbox)
    has_settlement = exists().where(
        and_(settlement.message_id == MemoryOutbox.message_id, settlement.job_kind == "settlement")
    )
    has_open_effect = exists().where(
        and_(
            effect.message_id == MemoryOutbox.message_id,
            effect.job_kind != "settlement",
            effect.status.notin_(sorted(OUTBOX_TERMINAL_STATUSES)),
        )
    )
    return [
        value
        for (value,) in db.query(MemoryOutbox.message_id)
        .filter(MemoryOutbox.job_kind == "pipeline", ~has_settlement, ~has_open_effect)
        .distinct()
        .all()
    ]


def reconcile_settlement_jobs() -> int:
    """Repair terminal historical rows that lack a settlement receipt."""

    with common.SessionLocal() as db:
        message_ids = _unsettled_terminal_message_ids(db)
    created = 0
    for message_id in message_ids:
        with common.SessionLocal() as db:
            row_id = _enqueue_settlement_if_ready(db, message_id, common._utcnow())
            db.commit()
            created += int(row_id is not None)
    return created
