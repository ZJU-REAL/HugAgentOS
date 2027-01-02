"""Nightly generation of personal homepage questions."""

from __future__ import annotations

import logging

from core.chat.suggestions import home as home_suggestions
from core.foundation.config.settings import settings
from core.foundation.db.threads import run_in_session
from orchestration.workers._worker_base import DailyCronScheduler, acquire_day_lock

logger = logging.getLogger(__name__)

_REDIS_LOCK_PREFIX = "home_suggestions:"

CRON_EXPRESSION = settings.schedulers.home_suggestions_cron
CRON_TIMEZONE = settings.schedulers.home_suggestions_timezone
ENABLED = settings.schedulers.home_suggestions_enabled
MAX_USERS = settings.schedulers.home_suggestions_max_users
CONCURRENCY = 3


class HomeSuggestionsScheduler(DailyCronScheduler):
    log_tag = "home-suggestions-cron"

    def _schedule_config(self):
        return ENABLED, CRON_EXPRESSION, CRON_TIMEZONE

    async def _fire_once(self) -> None:
        if not all(await run_in_session(home_suggestions.admin_switches)):
            logger.info("[home-suggestions-cron] switched off by the admin, skipping")
            return
        if not await acquire_day_lock(_REDIS_LOCK_PREFIX, timezone=CRON_TIMEZONE, log_tag=self.log_tag):
            return
        stats = await home_suggestions.generate_for_active_users(max_users=MAX_USERS, concurrency=CONCURRENCY)
        logger.info("[home-suggestions-cron] done: %s", stats)
