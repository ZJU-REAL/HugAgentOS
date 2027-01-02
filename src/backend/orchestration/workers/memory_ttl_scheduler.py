"""Daily memory-TTL sweep scheduler."""

from __future__ import annotations

import logging

from core.foundation.config.settings import settings
from orchestration.workers._worker_base import DailyCronScheduler, acquire_day_lock

logger = logging.getLogger(__name__)

_REDIS_LOCK_PREFIX = "memory:ttl_sweep:"

CRON_EXPRESSION = settings.schedulers.memory_ttl_cron
CRON_TIMEZONE = settings.schedulers.memory_ttl_timezone
ENABLED = settings.schedulers.memory_ttl_enabled


class MemoryTtlScheduler(DailyCronScheduler):
    log_tag = "memory-ttl-cron"

    def _schedule_config(self):
        return ENABLED, CRON_EXPRESSION, CRON_TIMEZONE

    async def _fire_once(self) -> None:
        if not await acquire_day_lock(_REDIS_LOCK_PREFIX, timezone=CRON_TIMEZONE, log_tag=self.log_tag):
            return
        from core.memory.vector.expiry import sweep_expired_memories

        stats = await sweep_expired_memories()
        logger.info(
            "[memory-ttl-cron] done: scanned=%s expired=%s deleted=%s",
            stats.get("scanned"), stats.get("expired"), stats.get("deleted"),
        )
