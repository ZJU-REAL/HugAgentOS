"""Nightly backstop for the evolution cycle."""

from __future__ import annotations

import asyncio
import logging

from core.foundation.config.settings import settings
from core.foundation.db.threads import run_db
from orchestration.workers._worker_base import DailyCronScheduler, acquire_day_lock

logger = logging.getLogger(__name__)

_REDIS_LOCK_PREFIX = "evolution:cycle:"

CRON_EXPRESSION = settings.schedulers.evolution_cron
CRON_TIMEZONE = settings.schedulers.evolution_timezone
ENABLED = settings.schedulers.evolution_enabled
BACKFILL_DAYS = settings.schedulers.evolution_backfill_days
BACKFILL_MAX_BATCHES = settings.schedulers.evolution_backfill_max_batches


class EvolutionCronScheduler(DailyCronScheduler):
    log_tag = "evolution-cron"

    def _schedule_config(self):
        return ENABLED, CRON_EXPRESSION, CRON_TIMEZONE

    async def _fire_once(self) -> None:
        from core.evolution.cycle.trigger import loop_enabled

        if not await run_db(loop_enabled):
            logger.info("[evolution-cron] the learning loop is switched off, skipping tonight")
            return
        if not await acquire_day_lock(_REDIS_LOCK_PREFIX, timezone=CRON_TIMEZONE, log_tag=self.log_tag):
            return
        from core.evolution.backfill import backfill_episodes
        from core.evolution.cycle.loop import run_evolution_cycle

        loop = asyncio.get_running_loop()
        try:
            stats = await loop.run_in_executor(
                None,
                lambda: backfill_episodes(days=BACKFILL_DAYS, batch_size=200, max_batches=BACKFILL_MAX_BATCHES),
            )
            logger.info(
                "[evolution-cron] backfill: scanned=%s created=%s skipped=%s",
                stats.get("scanned"), stats.get("created"), stats.get("skipped"),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[evolution-cron] backfill failed: %s", exc)

        report = await loop.run_in_executor(None, lambda: run_evolution_cycle(limit=800))
        logger.info(
            "[evolution-cron] done: episodes=%s patterns=%s candidates=%s",
            report.get("episodes"), report.get("patterns"), len(report.get("candidates") or []),
        )
