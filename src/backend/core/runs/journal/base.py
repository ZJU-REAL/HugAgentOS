"""What every transaction of the run journal starts from: the lease check and the operation log."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable, Mapping, Optional

from core.foundation.db.engine import SessionLocal
from core.foundation.db.models import ChatRun, ChatRunOperation
from core.foundation.infra.time import as_utc, utc_now
from core.runs.constants import LIVE_STATUSES
from core.runs.journal.types import JournalReceipt, RunLeaseLost, RunNotFound
from sqlalchemy.orm import Session, sessionmaker, undefer


class JournalTransactions:
    def __init__(
        self,
        session_factory: sessionmaker = SessionLocal,
        *,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self.sessions = session_factory
        self._clock = clock

    def _holds_lease(self, row: Any, owner: str) -> bool:
        expires = as_utc(row.lease_expires_at)
        now = as_utc(self._clock())
        return not (
            row.status not in LIVE_STATUSES
            or row.lease_owner != owner
            or expires is None
            or now is None
            or expires <= now
        )

    def locked_owned_run(
        self, db: Session, run_id: str, owner: str, *, with_snapshot: bool = False
    ) -> ChatRun:
        query = db.query(ChatRun).filter(ChatRun.run_id == run_id)
        if with_snapshot:
            query = query.options(undefer(ChatRun.recovery_snapshot))
        row = query.with_for_update().one_or_none()
        if row is None:
            raise RunNotFound(run_id)
        if not self._holds_lease(row, owner):
            raise RunLeaseLost(run_id)
        return row

    @staticmethod
    def append_locked(
        db: Session,
        row: ChatRun,
        *,
        owner: str,
        operation_type: str,
        phase: str,
        safety: str,
        payload: Optional[Mapping[str, Any]],
        snapshot_version: Optional[int] = None,
    ) -> JournalReceipt:
        next_seq = int(row.operation_seq or 0) + 1
        version = int(row.snapshot_version if snapshot_version is None else snapshot_version)
        db.add(
            ChatRunOperation(
                run_id=row.run_id,
                operation_seq=next_seq,
                operation_type=operation_type,
                phase=phase,
                safety=safety,
                owner=owner,
                snapshot_version=version,
                payload=dict(payload or {}) or None,
            )
        )
        row.operation_seq = next_seq
        row.run_phase = phase
        row.last_operation_safety = safety
        return JournalReceipt(
            run_id=row.run_id,
            operation_seq=next_seq,
            snapshot_version=version,
            phase=phase,
        )
