"""Periodic recovery and stale-run maintenance."""

from __future__ import annotations

import asyncio

from core.chat.worker.recovery import orphan_runs
import core.foundation.db.engine as engine
from core.runs import constants as run_constants
import core.runs.ownership as ownership
import core.runs.watchdog as watchdog
from core.foundation.db.threads import run_db
from core.foundation.infra.logging import get_logger

logger = get_logger(__name__)

# The cleanup reads whole history tables and only removes week-old records.
_PRUNE_INTERVAL_SEC = 3600.0


async def run_stale_reaper_loop() -> None:
    """Recover expired leases frequently and run the slower stale watchdog."""
    loop = asyncio.get_running_loop()
    next_reap_at = next_prune_at = loop.time() + run_constants.STALE_REAPER_INTERVAL_SEC
    while True:
        try:
            await asyncio.sleep(run_constants.RUN_RECOVERY_INTERVAL_SEC)
            await run_db(ownership.release_abandoned_writers)
            await orphan_runs.recover_orphan_runs()
            if loop.time() >= next_reap_at:
                next_reap_at = loop.time() + run_constants.STALE_REAPER_INTERVAL_SEC
                await watchdog.reap_stale_runs()
            if loop.time() >= next_prune_at:
                next_prune_at = loop.time() + _PRUNE_INTERVAL_SEC
                from core.runs.tool_effects.journal import ToolEffectJournal

                pruned = await asyncio.to_thread(
                    ToolEffectJournal(engine.SessionLocal).prune_settled
                )
                if pruned:
                    logger.info("tool_effect_ledger_pruned", count=pruned)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.warning("chat_run_stale_reaper_iteration_failed", exc_info=True)
