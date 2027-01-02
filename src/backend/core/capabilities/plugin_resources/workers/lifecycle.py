"""Background upkeep of plugin workers while the application runs."""

import asyncio
import logging
import os
from contextlib import asynccontextmanager

from core.capabilities.plugin_resources.workers import prewarm, service
from core.capabilities.plugin_resources.workers.deadlines import restore
from core.foundation.db.threads import run_in_session
from core.foundation.harness.registry.resource_owners import resource_owner


def _collect(db):
    resource_owner().collect(db)
    db.commit()


@asynccontextmanager
async def lifespan(app):
    cursor = ""
    while True:
        cursor = await restore(after=cursor)
        if not cursor:
            break
    prewarm.resume()

    async def sweep():
        cursor = ""
        owner_cursor = ""
        while True:
            await asyncio.sleep(int(os.getenv("PLUGIN_RESOURCE_RECONCILE_SECONDS", "30")))
            try:
                owner_cursor = await resource_owner().sweep(owner_cursor)
                cursor = await service.reconcile(after=cursor)
                await run_in_session(_collect)
            except Exception as exc:
                logging.getLogger(__name__).warning(
                    "Resource reconciliation failed: %s", type(exc).__name__
                )

    task = asyncio.create_task(sweep())
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await prewarm.stop()
