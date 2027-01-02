"""Database-authoritative queue for steer, follow-up and next-run inputs."""

from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Callable, Optional

from core.foundation.db.engine import SessionLocal
from core.foundation.db.models import ChatRun, ChatSteerQueueItem
from core.foundation.infra import change_signal
from core.foundation.infra.time import as_utc, utc_now
from core.runs.constants import LIVE_STATUSES
from sqlalchemy import and_, case, func, or_
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, sessionmaker

_DELIVERY_MODE_ALIASES = {
    "steer": "steer",
    "followup": "follow_up",
    "follow_up": "follow_up",
    "nextrun": "next_run",
    "next_run": "next_run",
}

# States of an input no model has seen yet.
_UNAPPLIED = ("accepted", "claimed")


class SteerQueueError(RuntimeError):
    pass


class SteerQueueConflict(SteerQueueError):
    pass


class SteerClaimLost(SteerQueueError):
    pass


@dataclass(frozen=True)
class SteerRecord:
    queue_id: str
    steer_id: str
    chat_id: str
    user_id: str
    target_run_id: Optional[str]
    steer_seq: int
    target_operation_seq: Optional[int]
    delivery_mode: str
    status: str
    message: str
    claim_owner: Optional[str]
    lease_expires_at: Optional[datetime]
    delivery_attempt: int
    superseded_by: Optional[str]
    applied_run_id: Optional[str]
    applied_source_run_id: Optional[str]
    applied_operation_seq: Optional[int]

    def as_payload(self) -> dict:
        data = asdict(self)
        data["run_id"] = data.pop("target_run_id")
        data["lease_expires_at"] = (
            self.lease_expires_at.isoformat() if self.lease_expires_at else None
        )
        return data


def _opt_str(value: object) -> Optional[str]:
    return str(value) if value else None


def _opt_int(value: object) -> Optional[int]:
    return int(value) if value is not None else None


def _record(row: ChatSteerQueueItem) -> SteerRecord:
    return SteerRecord(
        queue_id=str(row.queue_id),
        steer_id=str(row.steer_id),
        chat_id=str(row.chat_id),
        user_id=str(row.user_id),
        target_run_id=_opt_str(row.target_run_id),
        steer_seq=int(row.steer_seq),
        target_operation_seq=_opt_int(row.target_operation_seq),
        delivery_mode=str(row.delivery_mode),
        status=str(row.status),
        message=str(row.message),
        claim_owner=_opt_str(row.lease_owner),
        lease_expires_at=row.lease_expires_at,
        delivery_attempt=int(row.delivery_attempt or 0),
        superseded_by=_opt_str(row.superseded_by),
        applied_run_id=_opt_str(row.applied_run_id),
        applied_source_run_id=_opt_str(row.applied_source_run_id),
        applied_operation_seq=_opt_int(row.applied_operation_seq),
    )


def normalize_delivery_mode(value: str) -> str:
    normalized = _DELIVERY_MODE_ALIASES.get(str(value or "steer").replace("-", "_").lower())
    if normalized is None:
        raise ValueError(f"unsupported delivery mode: {value}")
    return normalized


def _claimable_filter(now: datetime):
    return or_(
        ChatSteerQueueItem.status == "accepted",
        and_(ChatSteerQueueItem.status == "claimed", ChatSteerQueueItem.lease_expires_at <= now),
    )


def _claim_update(
    db: Session, queue_id: str, claimable, owner: str, expires: datetime, now: datetime
) -> int:
    Q = ChatSteerQueueItem
    return (
        db.query(Q)
        .filter(Q.queue_id == queue_id, claimable)
        .update(
            {
                Q.status: "claimed",
                Q.lease_owner: owner,
                Q.lease_expires_at: expires,
                Q.claimed_at: now,
                Q.delivery_attempt: Q.delivery_attempt + 1,
                Q.updated_at: now,
            },
            synchronize_session=False,
        )
    )


@dataclass(frozen=True)
class _NewInput:
    """An input as its sender identified it; sent again it must be the same one."""

    chat_id: str
    steer_id: str
    target_run_id: str
    user_id: str
    delivery_mode: str
    message: str

    def same_as(self, row: ChatSteerQueueItem) -> bool:
        return (
            _opt_str(row.target_run_id) == self.target_run_id
            and str(row.user_id) == self.user_id
            and str(row.delivery_mode) == self.delivery_mode
            and str(row.message) == self.message
        )


class SteerQueue:
    """Short-transaction state machine.

    Accepting a steer announces it (:func:`core.foundation.infra.change_signal.steer_key`)
    after the commit, so the target run's hook asks the queue only when
    something arrived. The announcement is only a hint: every claim decision is
    made here. Only ``steer`` items are announced: they are claimed by a running
    hook, while the other modes wait for the run's end.
    """

    def __init__(
        self,
        session_factory: sessionmaker = SessionLocal,
        *,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._sessions = session_factory
        self._clock = clock

    @staticmethod
    def _repeated_accept(db: Session, new: _NewInput) -> Optional[SteerRecord]:
        """The record an earlier accept of this steer left, or None.

        A repeated (idempotent) accept commits nothing but announces again: it
        is the retry of a request whose first announcement may have been lost.
        """
        Q = ChatSteerQueueItem
        existing = (
            db.query(Q).filter(Q.chat_id == new.chat_id, Q.steer_id == new.steer_id).one_or_none()
        )
        if existing is None:
            return None
        if not new.same_as(existing):
            raise SteerQueueConflict(
                "steer_id already belongs to a different run, message, or delivery mode"
            )
        record = _record(existing)
        if record.delivery_mode == "steer" and record.status == "accepted" and record.target_run_id:
            change_signal.announce(change_signal.steer_key(record.target_run_id))
        return record

    def accept(
        self,
        *,
        target_run_id: Optional[str],
        chat_id: str,
        user_id: str,
        steer_id: str,
        message: str,
        delivery_mode: str = "steer",
        replace_latest: bool = True,
    ) -> SteerRecord:
        mode = normalize_delivery_mode(delivery_mode)
        text = str(message or "").strip()
        if not text or len(text) > 10_000:
            raise ValueError("steer message must contain 1..10000 characters")
        if not steer_id or len(str(steer_id)) > 64:
            raise ValueError("steer_id must contain 1..64 characters")
        if not target_run_id:
            raise SteerQueueConflict(f"{mode} requires an active target run")

        new = _NewInput(chat_id, str(steer_id), target_run_id, user_id, mode, text)
        for attempt in range(8):
            try:
                with self._sessions() as db:
                    repeated = self._repeated_accept(db, new)
                    if repeated is not None:
                        return repeated
                    return self._insert(db, new, replace_latest=replace_latest)
            except IntegrityError:
                with self._sessions() as db:
                    repeated = self._repeated_accept(db, new)
                    if repeated is not None:
                        return repeated
            except OperationalError as exc:
                if "locked" not in str(exc).lower() or attempt == 7:
                    raise
            time.sleep(0.005 * (attempt + 1))
        raise SteerQueueConflict("could not allocate a monotonic steer sequence")

    def _insert(self, db: Session, new: _NewInput, *, replace_latest: bool) -> SteerRecord:
        """Append one input behind the chat's others, under the lock of the run it is for."""
        Q = ChatSteerQueueItem
        now = self._clock()
        queue_id = f"steerq_{uuid.uuid4().hex}"
        run = (
            db.query(ChatRun)
            .filter(ChatRun.run_id == new.target_run_id)
            .with_for_update()
            .one_or_none()
        )
        if run is None or run.chat_id != new.chat_id or run.user_id != new.user_id:
            raise SteerQueueConflict("target run does not belong to this chat/user")
        if run.status not in LIVE_STATUSES:
            raise SteerQueueConflict("target run is no longer active")
        last_seq = db.query(func.max(Q.steer_seq)).filter(Q.chat_id == new.chat_id).scalar()
        if replace_latest and new.delivery_mode == "steer":
            db.query(Q).filter(
                Q.target_run_id == new.target_run_id,
                Q.delivery_mode == "steer",
                Q.status == "accepted",
            ).update(
                {Q.status: "superseded", Q.superseded_by: queue_id, Q.updated_at: now},
                synchronize_session=False,
            )
        row = Q(
            queue_id=queue_id,
            steer_id=new.steer_id,
            chat_id=new.chat_id,
            user_id=new.user_id,
            target_run_id=new.target_run_id,
            steer_seq=int(last_seq or 0) + 1,
            target_operation_seq=int(run.operation_seq or 0) + 1,
            delivery_mode=new.delivery_mode,
            status="accepted",
            message=new.message,
            delivery_attempt=0,
            accepted_at=now,
            updated_at=now,
        )
        db.add(row)
        if new.delivery_mode == "steer":
            change_signal.announce_on_commit(db, change_signal.steer_key(new.target_run_id))
        db.commit()
        db.refresh(row)
        return _record(row)

    def claim_next(
        self, target_run_id: str, *, owner: str, lease_seconds: int = 90
    ) -> Optional[SteerRecord]:
        if not owner:
            raise ValueError("claim owner is required")
        Q = ChatSteerQueueItem
        for _attempt in range(8):
            now = self._clock()
            expires = now + timedelta(seconds=max(1, int(lease_seconds)))
            claimable = _claimable_filter(now)
            with self._sessions() as db:
                candidate = (
                    db.query(Q)
                    .filter(Q.target_run_id == target_run_id, Q.delivery_mode == "steer", claimable)
                    .order_by(Q.steer_seq)
                    .first()
                )
                if candidate is None:
                    return None
                affected = _claim_update(db, candidate.queue_id, claimable, owner, expires, now)
                db.commit()
                if affected:
                    db.expire_all()
                    return _record(db.get(Q, candidate.queue_id))
        return None

    def claim_batch(
        self,
        target_run_id: str,
        *,
        owner: str,
        max_items: int = 20,
        max_chars: int = 20_000,
        lease_seconds: int = 90,
    ) -> list[SteerRecord]:
        """Lease every claimable steer for one boundary, oldest first."""
        if not owner:
            raise ValueError("claim owner is required")
        if int(max_items) < 1:
            raise ValueError("max_items must be at least 1")
        now = self._clock()
        expires = now + timedelta(seconds=max(1, int(lease_seconds)))
        claimable = _claimable_filter(now)
        Q = ChatSteerQueueItem
        with self._sessions() as db:
            candidates = (
                db.query(Q.queue_id, Q.message)
                .filter(Q.target_run_id == target_run_id, Q.delivery_mode == "steer", claimable)
                .order_by(Q.steer_seq)
                .limit(int(max_items))
                .all()
            )
            chosen: list[str] = []
            chars = 0
            for queue_id, message in candidates:
                chars += len(str(message or ""))
                if chosen and chars > int(max_chars):
                    break
                chosen.append(str(queue_id))
            claimed = [
                qid for qid in chosen if _claim_update(db, qid, claimable, owner, expires, now)
            ]
            db.commit()
            if not claimed:
                return []
            db.expire_all()
            rows = db.query(Q).filter(Q.queue_id.in_(claimed)).order_by(Q.steer_seq).all()
            return [_record(row) for row in rows]

    @staticmethod
    def mark_applied_in_session(
        db: Session,
        *,
        queue_id: str,
        claim_owner: str,
        applied_run_id: str,
        applied_operation_seq: int,
        now: Optional[datetime] = None,
    ) -> bool:
        applied_at = now or utc_now()
        Q = ChatSteerQueueItem
        affected = (
            db.query(Q)
            .filter(Q.queue_id == queue_id, Q.status == "claimed", Q.lease_owner == claim_owner)
            .update(
                {
                    Q.status: "applied",
                    Q.applied_run_id: applied_run_id,
                    Q.applied_source_run_id: applied_run_id,
                    Q.applied_operation_seq: int(applied_operation_seq),
                    Q.applied_at: applied_at,
                    Q.lease_owner: None,
                    Q.lease_expires_at: None,
                    Q.updated_at: applied_at,
                },
                synchronize_session=False,
            )
        )
        if not affected:
            raise SteerClaimLost(queue_id)
        return True

    @staticmethod
    def retarget_waiting(db: Session, *, chat_id: str, from_runs, to_run: str) -> int:
        """Point steers the finished ``from_runs`` never applied at ``to_run``, free to
        claim again; returns how many moved."""
        Q = ChatSteerQueueItem
        return (
            db.query(Q)
            .filter(
                Q.chat_id == chat_id,
                Q.status.in_(_UNAPPLIED),
                Q.delivery_mode == "steer",
                Q.target_run_id.in_(list(from_runs)),
            )
            .update(
                {
                    Q.target_run_id: to_run,
                    Q.status: "accepted",
                    Q.lease_owner: None,
                    Q.lease_expires_at: None,
                },
                synchronize_session=False,
            )
        )

    @staticmethod
    def consume_next_handoff_in_session(
        db: Session,
        *,
        source_run_id: str,
        root_run_id: Optional[str] = None,
        chat_id: str,
        applied_run_id: Optional[str] = None,
        applied_operation_seq: Optional[int] = None,
        now: Optional[datetime] = None,
    ) -> Optional[SteerRecord]:
        """Take the oldest input the finished source run leaves, for its successor.

        Called in the transaction that ends the source run. A steer that run had
        leased but never applied is still ``claimed``: its claimer is gone with
        the run, so it is handed over like one nobody claimed.
        """
        applied_at = now or utc_now()
        handoff_targets = {source_run_id, str(root_run_id or source_run_id)}
        Q = ChatSteerQueueItem
        candidate = (
            db.query(Q)
            .filter(
                Q.chat_id == chat_id,
                or_(
                    and_(
                        Q.delivery_mode.in_(("steer", "follow_up")),
                        Q.target_run_id.in_(handoff_targets),
                        Q.status.in_(_UNAPPLIED),
                    ),
                    and_(Q.delivery_mode == "next_run", Q.status == "accepted"),
                ),
            )
            .order_by(Q.steer_seq)
            .with_for_update()
            .first()
        )
        if candidate is None:
            return None
        next_run_id = (
            applied_run_id
            or f"run_{uuid.uuid5(uuid.NAMESPACE_URL, f'steer-handoff:{candidate.queue_id}').hex[:16]}"
        )
        affected = (
            db.query(Q)
            .filter(Q.queue_id == candidate.queue_id, Q.status.in_(_UNAPPLIED))
            .update(
                {
                    Q.status: "applied",
                    Q.applied_run_id: next_run_id,
                    Q.applied_source_run_id: source_run_id,
                    Q.applied_operation_seq: applied_operation_seq,
                    Q.applied_at: applied_at,
                    Q.lease_owner: None,
                    Q.lease_expires_at: None,
                    Q.delivery_attempt: Q.delivery_attempt + 1,
                    Q.updated_at: applied_at,
                },
                synchronize_session=False,
            )
        )
        if not affected:
            return None
        db.flush()
        db.expire_all()
        return _record(db.get(Q, candidate.queue_id))

    def claimable_in(self, target_run_id: str) -> Optional[float]:
        """Seconds until a steer for this run can be claimed (read-only).

        ``0`` when one is claimable now; the time left on the earliest lease
        another claimer holds; ``None`` when no steer waits for this run.
        """
        now = self._clock()
        with self._sessions() as db:
            accepted, lease_ends = (
                db.query(
                    func.max(case((ChatSteerQueueItem.status == "accepted", 1), else_=0)),
                    func.min(
                        case(
                            (
                                ChatSteerQueueItem.status == "claimed",
                                ChatSteerQueueItem.lease_expires_at,
                            )
                        )
                    ),
                )
                .filter(
                    ChatSteerQueueItem.target_run_id == target_run_id,
                    ChatSteerQueueItem.delivery_mode == "steer",
                    ChatSteerQueueItem.status.in_(("accepted", "claimed")),
                )
                .one()
            )
        if accepted:
            return 0.0
        if lease_ends is None:
            return None
        return max(0.0, (as_utc(lease_ends) - now).total_seconds())

    def cancel(self, target_run_id: str, steer_id: str) -> bool:
        now = self._clock()
        Q = ChatSteerQueueItem
        with self._sessions() as db:
            affected = (
                db.query(Q)
                .filter(
                    Q.target_run_id == target_run_id, Q.steer_id == steer_id, _claimable_filter(now)
                )
                .update(
                    {
                        Q.status: "cancelled",
                        Q.cancelled_at: now,
                        Q.lease_owner: None,
                        Q.lease_expires_at: None,
                        Q.updated_at: now,
                    },
                    synchronize_session=False,
                )
            )
            db.commit()
            return bool(affected)

    def list_for_run(self, target_run_id: str) -> list[SteerRecord]:
        Q = ChatSteerQueueItem
        with self._sessions() as db:
            rows = (
                db.query(Q)
                .filter(
                    or_(Q.target_run_id == target_run_id, Q.applied_source_run_id == target_run_id)
                )
                .order_by(Q.steer_seq)
                .all()
            )
            return [_record(row) for row in rows]


__all__ = [
    "SteerClaimLost",
    "SteerQueue",
    "SteerQueueConflict",
    "SteerQueueError",
    "SteerRecord",
    "normalize_delivery_mode",
]
