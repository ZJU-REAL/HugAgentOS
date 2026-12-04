"""Nightly generation of personal homepage questions.

Runs ``core.chat.home_suggestions`` once a day under the shared Redis day-lock. The admin
switch is read when the job fires, so turning it on takes effect the same night.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Optional

from core.chat import home_suggestions
from core.db.threads import run_in_session
from orchestration.workers._worker_base import (
    acquire_day_lock,
    interruptible_sleep,
    seconds_until_next_cron,
)

logger = logging.getLogger(__name__)

_REDIS_LOCK_PREFIX = "home_suggestions:"
_LOCK_TTL_S = 3600

# After the evolution (03:45) and memory-TTL (04:15) passes.
CRON_EXPRESSION = os.getenv("HOME_SUGGESTIONS_CRON", "45 4 * * *")
CRON_TIMEZONE = os.getenv("HOME_SUGGESTIONS_TZ", "Asia/Shanghai")
ENABLED = (os.getenv("HOME_SUGGESTIONS_ENABLED", "true") or "").lower() not in (
    "0",
    "false",
    "no",
    "off",
)
MAX_USERS = int(os.getenv("HOME_SUGGESTIONS_MAX_USERS", "500") or 500)
CONCURRENCY = 3


class HomeSuggestionsScheduler:
    def __init__(self) -> None:
        self._running = False
        self._task: Optional[asyncio.Task] = None

    async def start(self) -> None:
        if self._running or not ENABLED:
            logger.info("[home-suggestions-cron] disabled")
            return
        self._running = True
        self._task = asyncio.create_task(self._loop())
        logger.info("[home-suggestions-cron] started (%s %s)", CRON_EXPRESSION, CRON_TIMEZONE)

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            self._task = None

    async def _loop(self) -> None:
        while self._running:
            try:
                sleep_s = seconds_until_next_cron(CRON_EXPRESSION, CRON_TIMEZONE)
                logger.info("[home-suggestions-cron] next fire in %.0f s", sleep_s)
                await interruptible_sleep(sleep_s, lambda: self._running)
                if not self._running:
                    break
                await self._fire_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error("[home-suggestions-cron] loop error: %s", exc, exc_info=True)
                await asyncio.sleep(60)

    async def _fire_once(self) -> None:
        if not all(await run_in_session(home_suggestions.admin_switches)):
            logger.info("[home-suggestions-cron] switched off by the admin, skipping")
            return
        acquired = await acquire_day_lock(
            _REDIS_LOCK_PREFIX,
            timezone=CRON_TIMEZONE,
            ttl_s=_LOCK_TTL_S,
            log_tag="home-suggestions-cron",
        )
        if not acquired:
            return
        stats = await home_suggestions.generate_for_active_users(
            max_users=MAX_USERS, concurrency=CONCURRENCY
        )
        logger.info("[home-suggestions-cron] done: %s", stats)
