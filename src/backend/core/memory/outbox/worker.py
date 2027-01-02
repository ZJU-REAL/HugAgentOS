"""Durable memory outbox: dispatch, draining and lifecycle."""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import threading
import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Collection, Optional

from core.foundation.db.models import MemoryOutbox
from core.foundation.db.threads import run_db
from core.foundation.infra.time import utc_now
from core.memory.constants import OUTBOX_TERMINAL_STATUSES
from core.memory.outbox import common, jobs, leases, settlement
from core.memory.outbox.effect_lane import EffectLaneDeferred, ordered_l2_effect
from core.memory.vector.client import vectors_unavailable

logger = logging.getLogger(__name__)

_REBUILD_RECHECK_S = 15


def _new_worker_id(prefix: str = "") -> str:
    return f"{prefix}{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


async def _dispatch_job(row: MemoryOutbox) -> Any:
    handler = {
        "candidate": jobs.process_candidate,
        "pipeline": jobs.process_pipeline,
        "profile_compact": jobs.process_profile_compact,
        "profile_edit": jobs.process_profile_edit,
        "memory_edit": jobs.process_memory_edit,
        "settlement": jobs.process_settlement,
    }.get(row.job_kind)
    if handler is None:
        raise RuntimeError(f"unknown memory outbox job kind: {row.job_kind}")
    if row.layer == "L2:procedural" and row.scope_key:
        async with ordered_l2_effect(row.scope_key, row.id):
            return await handler(row)
    return await handler(row)


def _job_slots() -> asyncio.Semaphore:
    """How many jobs this process runs at once, interactive edits included."""
    state = process_state()
    with state.lock:
        if state.job_slots is None:
            state.job_slots = asyncio.Semaphore(common.settings.memory.bg_max_concurrency)
        return state.job_slots


async def _process_claimed(job_id: str, worker_id: str) -> None:
    lease_lost = asyncio.Event()
    heartbeat = asyncio.create_task(
        leases.lease_heartbeat(job_id, worker_id, lease_lost, asyncio.current_task())
    )
    try:
        async with _job_slots():
            row = await run_db(leases.leased_job, job_id, worker_id)
            if row is None:
                return
            result = await _dispatch_job(row)
    except asyncio.CancelledError:
        if lease_lost.is_set():
            logger.warning("[memory_outbox] lease lost; stopped job id=%s", job_id)
            return
        raise
    except EffectLaneDeferred as exc:
        await run_db(
            leases.defer_claim,
            job_id,
            worker_id,
            exc.retry_at,
            "waiting for an older L2 effect in this scope",
        )
    except Exception as exc:
        if vectors_unavailable():
            # Minutes, not a failure: attempts are for errors, and five are soon spent.
            retry_at = utc_now() + timedelta(seconds=_REBUILD_RECHECK_S)
            await run_db(
                leases.defer_claim,
                job_id,
                worker_id,
                retry_at,
                "memories are being embedded again",
            )
            return
        logger.warning("[memory_outbox] job failed id=%s: %s", job_id, exc)
        await run_db(settlement.finish_failure, job_id, worker_id, exc)
    else:
        try:
            await run_db(settlement.finish_success, job_id, worker_id, result)
        except Exception as exc:
            logger.warning("[memory_outbox] acknowledgement failed id=%s: %s", job_id, exc)
            await run_db(settlement.finish_failure, job_id, worker_id, exc)
    finally:
        heartbeat.cancel()
        try:
            await heartbeat
        except asyncio.CancelledError:
            pass


async def drain_outbox(
    *,
    max_jobs: Optional[int] = 100,
    worker_id: Optional[str] = None,
    wake: Optional[asyncio.Event] = None,
) -> int:
    """Process due jobs until none is left; returns how many.

    Users are served side by side, up to ``bg_max_concurrency`` of them, so one slow model
    call does not hold up everybody. Jobs of one user keep their order. ``wake`` announces
    jobs admitted while others are still running.
    """
    worker = worker_id or _new_worker_id()
    wake = wake or asyncio.Event()
    running: dict[asyncio.Task, str] = {}
    started = 0

    async def fill() -> None:
        nonlocal started
        while len(running) < common.settings.memory.bg_max_concurrency and (
            max_jobs is None or started < max_jobs
        ):
            claimed = await run_db(
                leases.claim_next, worker, frozenset(filter(None, running.values()))
            )
            if claimed is None:
                return
            job_id, user_id = claimed
            running[
                asyncio.create_task(
                    _process_claimed(job_id, worker), name=f"memory-outbox:{job_id}"
                )
            ] = user_id
            started += 1

    try:
        await fill()
        while running:
            await _next_change(running, wake)
            for task in [task for task in running if task.done()]:
                del running[task]
                task.result()
            await fill()
    except Exception:
        # Jobs already running own their leases and finish on their own.
        await asyncio.gather(*running, return_exceptions=True)
        raise
    except asyncio.CancelledError:
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)
        raise
    return started


async def _next_change(running: Collection[asyncio.Task], wake: asyncio.Event) -> None:
    """Wait until a job ends, another is admitted, or a retry may have come due."""
    woken = asyncio.create_task(wake.wait())
    try:
        await asyncio.wait(
            {*running, woken},
            timeout=common.settings.memory.outbox_poll_interval_s,
            return_when=asyncio.FIRST_COMPLETED,
        )
    finally:
        woken.cancel()
        wake.clear()


async def consume_outbox_job(job_id: str, *, wait_s: float = 5.0) -> dict[str, Any]:
    """Try an admitted interactive edit now, while leaving retry durability intact."""
    worker_id = _new_worker_id("api:")
    if await run_db(leases.claim_specific, job_id, worker_id):
        await _process_claimed(job_id, worker_id)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + max(0.0, wait_s)
    while True:
        snapshot = await run_db(leases.get_outbox_job, job_id)
        if snapshot is None:
            raise RuntimeError(f"outbox job disappeared: {job_id}")
        if (
            snapshot["status"] in OUTBOX_TERMINAL_STATUSES
            or snapshot["status"] == "retry"
            or loop.time() >= deadline
        ):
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
        await run_db(leases.release_worker_leases, self.worker_id)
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
                processed = await drain_outbox(
                    max_jobs=None, worker_id=self.worker_id, wake=self._wake
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("[memory_outbox] worker drain failed; retrying")
                processed = 0
            if processed:
                continue
            try:
                await asyncio.wait_for(
                    self._wake.wait(), timeout=common.settings.memory.outbox_poll_interval_s
                )
            except asyncio.TimeoutError:
                pass
            finally:
                self._wake.clear()


@dataclass
class WorkerState:
    active_worker: Optional["MemoryOutboxWorker"] = None
    job_slots: Optional[asyncio.Semaphore] = None
    lock: threading.Lock = field(default_factory=threading.Lock)


_STATE = WorkerState()


def process_state() -> WorkerState:
    return _STATE
