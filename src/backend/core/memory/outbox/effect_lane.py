"""Cross-process serialization for ordered L2 external effects."""

from __future__ import annotations

import asyncio
import hashlib
import threading
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from core.foundation.db.engine import SessionLocal
from core.foundation.db.models import MemoryOutbox
from core.foundation.infra.concurrency.background import run_effect
from core.foundation.infra.time import as_utc
from sqlalchemy import text

_TURN_POLL_S = 1.0  # until a job behind an unfinished older one asks again
_LOCK_POLL_S = 0.25


class EffectLaneDeferred(RuntimeError):
    def __init__(self, retry_at: datetime) -> None:
        super().__init__("an older L2 effect must finish first")
        self.retry_at = retry_at


def _local_lock(scope_key: str) -> threading.Lock:
    with process_state().local_locks_guard:
        return process_state().local_locks.setdefault(scope_key, threading.Lock())


def _advisory_key(scope_key: str) -> int:
    return int.from_bytes(
        hashlib.sha256(scope_key.encode("utf-8")).digest()[:8],
        byteorder="big",
        signed=True,
    )


def _oldest_nonterminal(db, scope_key: str):
    return (
        db.query(
            MemoryOutbox.id,
            MemoryOutbox.next_attempt_at,
        )
        .filter(
            MemoryOutbox.scope_key == scope_key,
            MemoryOutbox.layer == "L2:procedural",
            MemoryOutbox.status.notin_(("succeeded", "quarantined")),
        )
        .order_by(MemoryOutbox.created_at.asc(), MemoryOutbox.id.asc())
        .first()
    )


class _Lane:
    """The lane's session, touched only from worker threads.

    The PostgreSQL advisory lock is transaction-scoped, so the lane must keep
    one connection for the whole effect; async code holds this object, never
    the session, and every method runs through ``run_effect``.
    """

    def __init__(self) -> None:
        self.db = SessionLocal()

    def dialect(self) -> str:
        return self.db.bind.dialect.name if self.db.bind is not None else ""

    def try_lock(self, scope_key: str) -> bool:
        return bool(
            self.db.scalar(
                text("SELECT pg_try_advisory_xact_lock(:lane_key)"),
                {"lane_key": _advisory_key(scope_key)},
            )
        )

    def oldest(self, scope_key: str):
        return _oldest_nonterminal(self.db, scope_key)

    def rollback(self) -> None:
        self.db.rollback()

    def commit(self) -> None:
        self.db.commit()

    def close(self) -> None:
        self.db.close()


@asynccontextmanager
async def ordered_l2_effect(scope_key: str, job_id: str):
    """Wait for this candidate's turn, then hold one lane through its effect.

    PostgreSQL uses a transaction-scoped advisory lock, which the server
    releases if the process dies. SQLite tests use a process-local lock. After
    acquiring, the candidate must still be the oldest non-terminal row in its
    scope; a later worker can therefore never overtake a crashed job and erase
    its external receipt before recovery checks it.
    """

    lane = await run_effect(_Lane)
    local = _local_lock(scope_key) if await run_effect(lane.dialect) != "postgresql" else None
    acquired = False
    try:
        if local is not None:
            while not local.acquire(blocking=False):
                await asyncio.sleep(0.05)
        else:
            while not await run_effect(lane.try_lock, scope_key):
                await run_effect(lane.rollback)  # Waiting must not keep a connection.
                await asyncio.sleep(_LOCK_POLL_S)
        acquired = True
        oldest = await run_effect(lane.oldest, scope_key)
        if oldest is None or str(oldest[0]) != job_id:
            # A claimed row keeps the time it was due, which has passed: without a floor the
            # jobs behind a crashed one would be claimed again and again until its lease ends.
            now = datetime.now(timezone.utc)
            due = as_utc(oldest[1]) if oldest is not None else None
            raise EffectLaneDeferred(
                due if due is not None and due > now else now + timedelta(seconds=_TURN_POLL_S)
            )
        try:
            yield
        except BaseException:
            await run_effect(lane.rollback)
            raise
        else:
            await run_effect(lane.commit)
    except asyncio.CancelledError:
        if acquired:
            await run_effect(lane.rollback)
        raise
    finally:
        await run_effect(lane.close)
        if local is not None and acquired:
            local.release()


@dataclass
class EffectLaneState:
    local_locks: dict[str, threading.Lock] = field(default_factory=lambda: {})
    local_locks_guard: object = field(default_factory=lambda: threading.Lock())


_STATE = EffectLaneState()


def process_state() -> EffectLaneState:
    return _STATE
