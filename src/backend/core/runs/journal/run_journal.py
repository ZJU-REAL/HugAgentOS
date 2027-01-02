"""Durable ownership, operation and recovery journal for ChatRun.

The database is the source of truth. Redis streams may be deleted or replayed
without changing whether work is accepted, owned, recoverable or terminal.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Callable, Mapping, Optional

from core.foundation.auth.scoped_access.api_key_runs import (
    authorize_run_execution,
    bind_request_key,
    require_admission_key,
)
from core.foundation.db.models import ChatRun
from core.foundation.infra.time import utc_now
from core.runs.constants import LIVE_STATUSES
from core.runs.journal.recovery import RunRecovery
from core.runs.journal.snapshot_json import merged_snapshot
from core.runs.journal.types import (
    JournalReceipt,
    NewRun,
    RecoveryDecision,
    RunJournalError,
    RunLeaseLost,
    RunNotFound,
)
from sqlalchemy import func, or_, update
from sqlalchemy.orm import Session


def _updated_run(db: Session, statement) -> Optional[ChatRun]:
    """Run an UPDATE of one run; the row as it left it, or None when it matched none."""
    return db.scalars(
        statement.returning(ChatRun).execution_options(
            synchronize_session=False, populate_existing=True
        )
    ).one_or_none()


class RunJournal(RunRecovery):
    """Small transaction boundary for the Harness 4.1 run journal."""

    def accept(
        self,
        *,
        run_id: str,
        message_id: str,
        chat_id: str,
        user_id: str,
        request_payload: Mapping[str, Any],
        recovery_snapshot: Optional[Mapping[str, Any]] = None,
        on_accept=None,
    ) -> ChatRun:
        """Commit acceptance before any in-process worker is created."""
        with self.sessions() as db:
            run = NewRun(run_id, message_id, chat_id, user_id, request_payload, recovery_snapshot)
            row = self.accept_in_session(db, run, now=self._clock())
            if on_accept is not None:
                on_accept(db, row)
            db.commit()
            db.refresh(row)
            db.expunge(row)
            return row

    @staticmethod
    def accept_in_session(db: Session, run: NewRun, *, now: Optional[datetime] = None) -> ChatRun:
        """Stage a pending run inside the caller's existing transaction."""
        accepted_at = now or utc_now()
        request_payload = bind_request_key(run.request_payload, run.user_id)
        require_admission_key(db, request_payload, run.user_id, accepted_at)
        snapshot = dict(run.recovery_snapshot or {})
        row = ChatRun(
            run_id=run.run_id,
            message_id=run.message_id,
            chat_id=run.chat_id,
            user_id=run.user_id,
            user_message_id=run.user_message_id,
            user_chat_seq=run.user_chat_seq,
            assistant_chat_seq=run.assistant_chat_seq,
            writer_slot=run.writer_slot,
            status="pending",
            request_payload=request_payload,
            last_event_offset=0,
            run_phase="accepted",
            operation_seq=0,
            snapshot_version=1 if snapshot else 0,
            recovery_snapshot=snapshot or None,
            last_operation_safety="replayable",
            created_at=accepted_at,
            updated_at=accepted_at,
        )
        db.add(row)
        db.flush()
        return row

    def claim(
        self, run_id: str, *, owner: str, lease_seconds: int, pending_only: bool = False
    ) -> bool:
        """Atomically acquire a free/expired lease; exactly one claimant wins."""
        now = self._clock()
        with self.sessions() as db:
            row = self._take_lease(
                db,
                run_id,
                owner=owner,
                lease_seconds=lease_seconds,
                pending_only=pending_only,
                now=now,
            )
            db.commit()
            return row is not None

    def start(self, run_id: str, *, owner: str, lease_seconds: int) -> Optional[datetime]:
        """Claim a pending run and record its worker in one transaction.

        Returns the instant the run was marked running, or None when it was not pending any
        more. The caller needs that instant for the first frame.
        """
        now = self._clock()
        with self.sessions() as db:
            row = self._take_lease(
                db, run_id, owner=owner, lease_seconds=lease_seconds, pending_only=True, now=now
            )
            if row is None:
                return None
            self.append_locked(
                db,
                row,
                owner=owner,
                operation_type="worker_started",
                phase="pre_model",
                safety="replayable",
                payload=None,
            )
            db.commit()
            return now

    @staticmethod
    def _take_lease(
        db: Session,
        run_id: str,
        *,
        owner: str,
        lease_seconds: int,
        pending_only: bool,
        now: datetime,
    ) -> Optional[ChatRun]:
        """The run as this claim left it, or None when it is not free to take."""
        if not owner:
            raise ValueError("owner is required")
        if not authorize_run_execution(db, run_id, now):
            return None
        return _updated_run(
            db,
            update(ChatRun)
            .where(
                ChatRun.run_id == run_id,
                ChatRun.status.in_(("pending",) if pending_only else LIVE_STATUSES),
                or_(
                    ChatRun.lease_owner.is_(None),
                    ChatRun.lease_expires_at.is_(None),
                    ChatRun.lease_expires_at <= now,
                    ChatRun.lease_owner == owner,
                ),
            )
            .values(
                status="running",
                lease_owner=owner,
                lease_expires_at=now + timedelta(seconds=max(1, int(lease_seconds))),
                started_at=func.coalesce(ChatRun.started_at, now),
                updated_at=now,
            ),
        )

    def renew(self, run_id: str, *, owner: str, lease_seconds: int) -> bool:
        now = self._clock()
        expires = now + timedelta(seconds=max(1, int(lease_seconds)))
        with self.sessions() as db:
            if not authorize_run_execution(db, run_id, now):
                return False
            affected = (
                db.query(ChatRun)
                .filter(
                    ChatRun.run_id == run_id,
                    ChatRun.status.in_(LIVE_STATUSES),
                    ChatRun.lease_owner == owner,
                    ChatRun.lease_expires_at > now,
                )
                .update(
                    {
                        ChatRun.lease_expires_at: expires,
                        ChatRun.updated_at: now,
                    },
                    synchronize_session=False,
                )
            )
            db.commit()
            return bool(affected)

    def require_lease(self, run_id: str, owner: str) -> None:
        """Raise unless ``owner`` still holds a live lease on ``run_id``.

        The same check ``locked_owned_run`` makes, without the write it exists
        to protect. An emitter fences every event, so this has to be a read: a
        write transaction per event is a disk flush per token on a device whose
        run journal is SQLite, and the person is watching the answer appear.
        """
        with self.sessions() as db:
            row = (
                db.query(ChatRun.status, ChatRun.lease_owner, ChatRun.lease_expires_at)
                .filter(ChatRun.run_id == run_id)
                .one_or_none()
            )
            if row is None:
                raise RunNotFound(run_id)
            if not self._holds_lease(row, owner):
                raise RunLeaseLost(run_id)

    def append_operation(
        self,
        run_id: str,
        *,
        owner: str,
        operation_type: str,
        phase: str,
        safety: str,
        payload: Optional[Mapping[str, Any]] = None,
        commit_effect: Optional[Callable[[Session], None]] = None,
    ) -> JournalReceipt:
        now = self._clock()
        with self.sessions() as db:
            row = self.locked_owned_run(db, run_id, owner)
            if commit_effect is not None:
                commit_effect(db)
            receipt = self.append_locked(
                db,
                row,
                owner=owner,
                operation_type=operation_type,
                phase=phase,
                safety=safety,
                payload=payload,
            )
            row.updated_at = now
            db.commit()
            return receipt

    def save_snapshot(
        self,
        run_id: str,
        *,
        owner: str,
        phase: str,
        snapshot: Mapping[str, Any],
        safety: str,
    ) -> JournalReceipt:
        now = self._clock()
        with self.sessions() as db:
            row = self.locked_owned_run(db, run_id, owner)
            version = int(row.snapshot_version or 0) + 1
            row.recovery_snapshot = merged_snapshot(db, dict(snapshot or {}))
            row.snapshot_version = version
            receipt = self.append_locked(
                db,
                row,
                owner=owner,
                operation_type="snapshot_saved",
                phase=phase,
                safety=safety,
                payload={"snapshot_keys": sorted(snapshot)},
                snapshot_version=version,
            )
            row.updated_at = now
            db.commit()
            return receipt

    def allocate_event_offset(
        self,
        run_id: str,
        *,
        owner: Optional[str] = None,
        terminal: bool = False,
        count: int = 1,
    ) -> int:
        """Reserve ``count`` consecutive durable SSE projection offsets; return the first.

        Live projections require the current lease owner. Terminal projections
        are allowed only after a terminal CAS has already won. Redis may lose
        an entry, but offsets never reset or get reused across recovery workers.

        A reservation is one serialized write, so an emitter that knows it is
        about to produce many events asks for a run of offsets and pays for one
        write instead of one per event. Offsets a reservation leaves unused are
        never emitted: readers order by offset and do not require them to be
        dense, and the next reservation still starts above them.
        """
        if count < 1:
            raise ValueError("count must be positive")
        now = self._clock()
        if terminal:
            allowed = [ChatRun.status.notin_(LIVE_STATUSES)]
        elif owner:
            allowed = [
                ChatRun.status.in_(LIVE_STATUSES),
                ChatRun.lease_owner == owner,
                ChatRun.lease_expires_at > now,
            ]
        else:
            raise ValueError("owner is required for a live projection")
        with self.sessions() as db:
            last = db.execute(
                update(ChatRun)
                .where(ChatRun.run_id == run_id, *allowed)
                .values(
                    last_event_offset=func.coalesce(ChatRun.last_event_offset, 0) + count,
                    updated_at=now,
                )
                .returning(ChatRun.last_event_offset)
                .execution_options(synchronize_session=False)
            ).scalar_one_or_none()
            if last is None:
                if db.query(ChatRun.run_id).filter(ChatRun.run_id == run_id).first() is None:
                    raise RunNotFound(run_id)
                if terminal:
                    raise RunJournalError(f"run {run_id} is not terminal")
                raise RunLeaseLost(run_id)
            db.commit()
            return int(last) - count + 1


__all__ = [
    "JournalReceipt",
    "RecoveryDecision",
    "RunJournal",
    "RunJournalError",
    "RunLeaseLost",
    "RunNotFound",
]
