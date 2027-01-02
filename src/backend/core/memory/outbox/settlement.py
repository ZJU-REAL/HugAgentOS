"""Durable memory outbox: transactional acknowledgement and settlement."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any, Iterator, Optional

from core.foundation.db.models import MemoryOutbox
from core.foundation.infra.hashing import stable_json_hash
from core.foundation.infra.time import utc_now
from core.memory.constants import OUTBOX_TERMINAL_STATUSES
from core.memory.outbox import common
from core.memory.outbox.settlement_port import memory_settlement
from sqlalchemy import and_, exists
from sqlalchemy.orm import aliased


def _lock_pipeline_row(db, message_id: str) -> Optional[MemoryOutbox]:
    query = (
        db.query(MemoryOutbox)
        .filter_by(message_id=message_id, job_kind="pipeline")
        .order_by(MemoryOutbox.created_at.asc(), MemoryOutbox.id.asc())
    )
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        query = query.with_for_update()
    return query.first()


def enqueue_settlement_if_ready(db, message_id: str, now: datetime) -> Optional[str]:
    """Insert settlement in the same transaction as the final effect ack."""
    if _lock_pipeline_row(db, message_id) is None:
        return None
    db.flush()
    effect_rows = (
        db.query(MemoryOutbox.status)
        .filter(MemoryOutbox.message_id == message_id, MemoryOutbox.job_kind != "settlement")
        .all()
    )
    if not effect_rows or any(status not in OUTBOX_TERMINAL_STATUSES for (status,) in effect_rows):
        return None
    candidate_hash = stable_json_hash({"message_id": message_id, "kind": "settlement"})
    existing = (
        db.query(MemoryOutbox.id)
        .filter_by(message_id=message_id, layer="settlement", candidate_hash=candidate_hash)
        .first()
    )
    if existing is not None:
        return str(existing[0])
    row_id = f"mout_settle_{candidate_hash[:24]}"
    db.add(MemoryOutbox(
        id=row_id,
        message_id=message_id,
        job_kind="settlement",
        layer="settlement",
        candidate_hash=candidate_hash,
        payload_json={"message_id": message_id},
        status="pending",
        next_attempt_at=now,
    ))
    return row_id


def _drop_conversation_copies(db, message_id: str) -> None:
    """Every effect of the turn is settled: its text, copied here to extract from, has no reader left.

    The rows stay, since their hashes are what keeps a repeated admission from running again.
    Quarantined ones keep their input for whoever looks into the failure.
    """
    db.query(MemoryOutbox).filter(
        MemoryOutbox.message_id == message_id,
        MemoryOutbox.job_kind.in_(("pipeline", "candidate", "settlement")),
        MemoryOutbox.status == "succeeded",
    ).update({"payload_json": {}, "result_json": None}, synchronize_session=False)


@contextmanager
def _owned_job(job_id: str, worker_id: str) -> Iterator[tuple[Any, Optional[MemoryOutbox]]]:
    """A transaction over a job this worker still holds, its pipeline row locked; the row is None
    once the lease moved on."""
    with common.SessionLocal() as db:
        row = db.get(MemoryOutbox, job_id)
        if row is None or row.status != "processing" or row.lease_owner != worker_id:
            yield db, None
            return
        _lock_pipeline_row(db, str(row.message_id))
        yield db, row
        db.commit()


def finish_success(job_id: str, worker_id: str, result: Any) -> Optional[str]:
    now = utc_now()
    with _owned_job(job_id, worker_id) as (db, row):
        if row is None:
            return None
        message_id = str(row.message_id)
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
                summary = result.get("summary") if isinstance(result, dict) else None
                memory_settlement().write_summary(db, message_id, summary)
                _drop_conversation_copies(db, message_id)
            enqueue_settlement_if_ready(db, message_id, now)
    return message_id if affected else None


def finish_failure(job_id: str, worker_id: str, error: Exception) -> Optional[str]:
    now = utc_now()
    cfg = common.settings.memory
    with _owned_job(job_id, worker_id) as (db, row):
        if row is None:
            return None
        message_id = str(row.message_id)
        quarantined = int(row.attempts or 0) >= cfg.outbox_max_attempts
        delay = cfg.outbox_retry_base_s * (2 ** max(0, int(row.attempts or 1) - 1))
        row.status = "quarantined" if quarantined else "retry"
        row.next_attempt_at = None if quarantined else now + timedelta(seconds=delay)
        row.lease_owner = None
        row.lease_expires_at = None
        row.last_error = str(error)[:2000]
        row.updated_at = now
        row.completed_at = now if quarantined else None
        if quarantined:
            enqueue_settlement_if_ready(db, message_id, now)
    return message_id


def _unsettled_terminal_message_ids(db) -> list[str]:
    settlement_row, effect = aliased(MemoryOutbox), aliased(MemoryOutbox)
    has_settlement = exists().where(
        and_(settlement_row.message_id == MemoryOutbox.message_id, settlement_row.job_kind == "settlement")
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
            row_id = enqueue_settlement_if_ready(db, message_id, utc_now())
            db.commit()
            created += int(row_id is not None)
    return created
