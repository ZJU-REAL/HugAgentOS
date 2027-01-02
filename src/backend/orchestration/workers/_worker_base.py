"""Shared primitives for background queue workers.

A day-lock so one instance fires per day, ``FOR UPDATE SKIP LOCKED`` claiming, a
bounded drain with a hard-stop budget, and the daily cron loop. The queue helpers
expect a model with ``status``, ``created_at`` and ``started_at`` columns.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable, List, Optional, Tuple

import pytz
from core.foundation.db.engine import SessionLocal
from core.foundation.db.threads import run_db
from core.foundation.infra.ephemeral import get_ephemeral_state
from core.foundation.infra.time import utc_now
from core.foundation.config.constants import DEFAULT_CRON_TIMEZONE

logger = logging.getLogger(__name__)

# A day-lock is held long enough that a crashed instance cannot wedge the next
# run forever, but long enough that a slow legitimate drain keeps its claim.
DEFAULT_DAY_LOCK_TTL_S = 3600


async def acquire_day_lock(
    prefix: str,
    *,
    timezone: str = DEFAULT_CRON_TIMEZONE,
    ttl_s: int = DEFAULT_DAY_LOCK_TTL_S,
    today: Optional[str] = None,
    log_tag: str = "worker",
) -> bool:
    """Try to become *the* instance running today's cycle.

    Returns ``False`` both when another instance holds the lock and when Redis
    is unreachable.  Failing closed is deliberate: a background cycle that
    silently runs twice is worse than one that skips a day, because duplicate
    candidate generation pollutes the evidence chain.
    """
    day = today or datetime.now(pytz.timezone(timezone)).strftime("%Y%m%d")
    lock_key = f"{prefix}{day}"
    try:
        acquired = await get_ephemeral_state().claim(lock_key, ttl=ttl_s)
    except Exception as exc:
        logger.warning("[%s] lock error, skipping fire (%s)", log_tag, exc)
        return False
    if not acquired:
        logger.info("[%s] another instance already holding today's lock", log_tag)
        return False
    logger.info("[%s] acquired lock %s", log_tag, lock_key)
    return True


def claim_next(
    model: Any,
    *,
    pk_field: str,
) -> Optional[str]:
    """Atomically flip one queued row to running and return its primary key.

    ``FOR UPDATE SKIP LOCKED`` is what makes concurrent workers safe: each one
    skips rows another worker already holds instead of blocking on them.  The
    row lock is released at commit, so a long LLM call afterwards never holds a
    database row.
    """
    with SessionLocal() as db:
        row = (
            db.query(model)
            .filter(model.status == "queued")
            .order_by(model.created_at.asc())
            .with_for_update(skip_locked=True)
            .first()
        )
        if row is None:
            return None
        row.status = "running"
        row.started_at = utc_now()
        db.commit()
        return getattr(row, pk_field)


def recover_stale(
    model: Any,
    *,
    timeout_minutes: int = 60,
    log_tag: str = "worker",
) -> int:
    """Return rows stuck in *running* back to the queue.

    A process that dies mid-item leaves its row claimed forever; without this,
    every restart would leak one slot.  Requeueing rather than failing them is
    the right default because the work is idempotent by construction — that is a
    precondition of using this base class, not an assumption about the caller.
    """
    cutoff = utc_now() - timedelta(minutes=timeout_minutes)
    try:
        with SessionLocal() as db:
            stale = (
                db.query(model).filter(model.status == "running", model.started_at < cutoff).all()
            )
            for row in stale:
                row.status = "queued"
            if stale:
                db.commit()
                logger.info("[%s] requeued %d stale running rows", log_tag, len(stale))
            return len(stale)
    except Exception as exc:
        logger.warning("[%s] stale recovery failed: %s", log_tag, exc)
        return 0


async def drain_queue(
    *,
    claim: Callable[[], Optional[str]],
    process: Callable[[str], Awaitable[None]],
    concurrency: int,
    semaphore: Optional[asyncio.Semaphore] = None,
    budget_check: Optional[Callable[[], Awaitable[Tuple[bool, Optional[str]]]]] = None,
    on_budget_exhausted: Optional[Callable[[str, Optional[str]], None]] = None,
    log_tag: str = "worker",
) -> int:
    """Run *concurrency* workers, each claiming until the queue is empty.

    ``budget_check`` is consulted per item, after the claim.  When it says stop,
    the already-claimed item is handed to ``on_budget_exhausted`` so the caller
    can mark it (rather than leaving it stranded in *running*) and the whole
    drain unwinds — a budget is a hard ceiling, not a per-item hint.
    """
    sem = semaphore or asyncio.Semaphore(max(1, concurrency))

    async def _worker() -> int:
        processed = 0
        while True:
            async with sem:
                item_id = await run_db(claim)
                if item_id is None:
                    return processed

                if budget_check is not None:
                    allowed, reason = await budget_check()
                    if not allowed:
                        logger.info("[%s] budget exhausted: %s", log_tag, reason)
                        if on_budget_exhausted is not None:
                            await run_db(on_budget_exhausted, item_id, reason)
                        return processed

                try:
                    await process(item_id)
                except Exception as exc:
                    # One poisoned item must not take down the drain; the item's
                    # own handler is responsible for recording its failure.
                    logger.error("[%s] item %s failed: %s", log_tag, item_id, exc, exc_info=exc)
                processed += 1

    results: List[Any] = await asyncio.gather(
        *(_worker() for _ in range(max(1, concurrency))), return_exceptions=True
    )
    total = 0
    for result in results:
        if isinstance(result, Exception):
            logger.error("[%s] worker crashed: %s", log_tag, result, exc_info=result)
        else:
            total += result
    return total


def seconds_until_next_cron(expression: str, timezone: str) -> float:
    """Seconds until the next cron fire, floored at 1s so we never busy-spin."""
    from croniter import croniter

    tz = pytz.timezone(timezone)
    now = datetime.now(tz)
    next_fire = croniter(expression, now).get_next(datetime)
    return max(1.0, (next_fire - now).total_seconds())


async def interruptible_sleep(seconds: float, is_running: Callable[[], bool]) -> None:
    """Sleep in chunks so a shutdown signal is honoured within a minute.

    A scheduler that sleeps until 2am cannot be stopped at 3pm without this.
    """
    remaining = seconds
    while remaining > 0 and is_running():
        chunk = min(remaining, 60.0)
        await asyncio.sleep(chunk)
        remaining -= chunk


class DailyCronScheduler:
    """Shared asyncio cron loop base for nightly/daily background schedulers."""

    log_tag: str = "cron"

    def __init__(self) -> None:
        self._running = False
        self._task: Optional[asyncio.Task] = None

    def _schedule_config(self) -> Tuple[bool, str, str]:
        raise NotImplementedError

    async def _fire_once(self) -> None:
        raise NotImplementedError

    async def start(self) -> None:
        enabled, expr, tz = self._schedule_config()
        if self._running or not enabled:
            logger.info("[%s] disabled", self.log_tag)
            return
        self._running = True
        self._task = asyncio.create_task(self._loop())
        logger.info("[%s] started (%s %s)", self.log_tag, expr, tz)

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            self._task = None

    async def _loop(self) -> None:
        while self._running:
            try:
                _, expr, tz = self._schedule_config()
                sleep_s = seconds_until_next_cron(expr, tz)
                logger.info("[%s] next fire in %.0f s", self.log_tag, sleep_s)
                await interruptible_sleep(sleep_s, lambda: self._running)
                if not self._running:
                    break
                await self._fire_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error("[%s] loop error: %s", self.log_tag, exc, exc_info=True)
                await asyncio.sleep(60)
