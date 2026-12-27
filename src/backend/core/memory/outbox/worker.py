"""Durable memory outbox: dispatch, draining and lifecycle."""
from __future__ import annotations

import asyncio
import logging
import os
import socket
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Optional

from core.db.models import MemoryOutbox
from core.db.threads import run_db, run_in_session
from core.memory.backend import vectors_unavailable
from core.memory.constants import OUTBOX_TERMINAL_STATUSES
from core.memory.effect_lane import EffectLaneDeferred, ordered_l2_effect
from core.memory.outbox import common, jobs, leases, settlement

logger = logging.getLogger(__name__)

_REBUILD_RECHECK_S = 15


def _new_worker_id(prefix: str = "") -> str:
    return f"{prefix}{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


def _claimed_row(db, job_id: str, worker_id: str) -> Optional[MemoryOutbox]:
    row = db.get(MemoryOutbox, job_id)
    if row is None or row.status != "processing" or row.lease_owner != worker_id:
        return None
    db.expunge(row)
    return row


async def _dispatch_job(row: MemoryOutbox) -> Any:
    if row.job_kind == "candidate":
        if row.layer == "L2:procedural" and row.scope_key:
            async with ordered_l2_effect(row.scope_key, row.id):
                return await jobs._process_candidate(row)
        return await jobs._process_candidate(row)
    handlers = {
        "pipeline": jobs._process_pipeline,
        "profile_compact": jobs._process_profile_compact,
        "profile_edit": jobs._process_profile_edit,
        "memory_edit": jobs._process_memory_edit,
        "settlement": jobs._process_settlement,
    }
    handler = handlers.get(row.job_kind)
    if handler is None:
        raise RuntimeError(f"unknown memory outbox job kind: {row.job_kind}")
    return await handler(row)


async def _process_claimed(job_id: str, worker_id: str) -> None:
    row = await run_in_session(_claimed_row, job_id, worker_id)
    owner_task = asyncio.current_task()
    if row is None or owner_task is None:
        return

    lease_lost = asyncio.Event()
    heartbeat = asyncio.create_task(leases._lease_heartbeat(job_id, worker_id, lease_lost, owner_task))
    try:
        from core.memory.pipeline import get_background_semaphore

        async with get_background_semaphore():
            if not await run_db(leases._owns_lease, job_id, worker_id):
                lease_lost.set()
                return
            result = await _dispatch_job(row)
    except asyncio.CancelledError:
        if lease_lost.is_set():
            logger.warning("[memory_outbox] lease lost; stopped job id=%s", job_id)
            return
        raise
    except EffectLaneDeferred as exc:
        await run_db(leases._defer_claim, job_id, worker_id, exc.retry_at, "waiting for an older L2 effect in this scope")
    except Exception as exc:
        if vectors_unavailable():
            # Minutes, not a failure: attempts are for errors, and five are soon spent.
            retry_at = common._utcnow() + timedelta(seconds=_REBUILD_RECHECK_S)
            await run_db(leases._defer_claim, job_id, worker_id, retry_at, "memories are being embedded again")
            return
        logger.warning("[memory_outbox] job failed id=%s: %s", job_id, exc)
        await run_db(settlement._finish_failure, job_id, worker_id, exc)
    else:
        try:
            await run_db(settlement._finish_success, job_id, worker_id, result)
        except Exception as exc:
            logger.warning("[memory_outbox] acknowledgement failed id=%s: %s", job_id, exc)
            await run_db(settlement._finish_failure, job_id, worker_id, exc)
    finally:
        heartbeat.cancel()
        try:
            await heartbeat
        except asyncio.CancelledError:
            pass


async def drain_outbox(*, max_jobs: int = 100, worker_id: Optional[str] = None) -> int:
    worker = worker_id or _new_worker_id()
    processed = 0
    while processed < max_jobs:
        job_id = await run_db(leases._claim_next, worker)
        if job_id is None:
            break
        await _process_claimed(job_id, worker)
        processed += 1
    return processed


async def consume_outbox_job(job_id: str, *, wait_s: float = 5.0) -> dict[str, Any]:
    """Try an admitted interactive edit now, while leaving retry durability intact."""
    worker_id = _new_worker_id("api:")
    if await run_db(leases._claim_specific, job_id, worker_id):
        await _process_claimed(job_id, worker_id)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + max(0.0, wait_s)
    while True:
        snapshot = await run_db(leases.get_outbox_job, job_id)
        if snapshot is None:
            raise RuntimeError(f"outbox job disappeared: {job_id}")
        if snapshot["status"] in OUTBOX_TERMINAL_STATUSES or snapshot["status"] == "retry" or loop.time() >= deadline:
            return snapshot
        await asyncio.sleep(0.05)


def kick_outbox_drain() -> None:
    """Wake the lifecycle-owned worker; never create an orphan consumer task."""
    worker = process_state().active_worker
    if worker is not None:
        worker.wake()


class MemoryOutboxWorker:
    def __init__(self) -> None:
        self._task: Optional[asyncio.Task] = None
        self._stop = asyncio.Event()
        self._wake = asyncio.Event()
        self._owner_loop: Optional[asyncio.AbstractEventLoop] = None
        self.worker_id = _new_worker_id()

    async def start(self) -> None:
        if self._task is None or self._task.done():
            self._stop.clear()
            self._wake.clear()
            await run_db(settlement.reconcile_settlement_jobs)
            self._owner_loop = asyncio.get_running_loop()
            process_state().active_worker = self
            self._task = asyncio.create_task(self._loop(), name="memory-outbox-worker")

    async def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if process_state().active_worker is self:
            process_state().active_worker = None
        if self._task is None:
            return
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
        await run_db(leases._release_worker_leases, self.worker_id)
        self._task = None

    def wake(self) -> None:
        """Wake the drain loop from either its owner loop or a worker thread."""
        loop = self._owner_loop
        try:
            on_loop = loop is None or asyncio.get_running_loop() is loop
        except RuntimeError:
            on_loop = False
        if on_loop:
            self._wake.set()
        else:
            loop.call_soon_threadsafe(self._wake.set)

    async def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                processed = await drain_outbox(max_jobs=100, worker_id=self.worker_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("[memory_outbox] worker drain failed; retrying")
                processed = 0
            if processed:
                continue
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=common.settings.memory.outbox_poll_interval_s)
            except asyncio.TimeoutError:
                pass
            finally:
                self._wake.clear()


@dataclass
class WorkerState:
    active_worker: Optional["MemoryOutboxWorker"] = None


_STATE = WorkerState()


def process_state() -> WorkerState:
    return _STATE
