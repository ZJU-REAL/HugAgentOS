"""What a completed reply still owes the user's files, done in the parent execution context.

Workspace pins use ContextVars and must be written in the framework task, after
all finish hooks return. A failed pin leaves the guard eligible for retry.
"""
from __future__ import annotations

import logging

from core.agent.loop import pinned_files

logger = logging.getLogger(__name__)


async def finish_deliveries(deliveries, file_ids: list[str]) -> bool:
    """Settle delivered files that commands replaced, then deliver what the agent forgot to.

    Returns whether any forgotten file was delivered. Never fails the reply it follows.
    """
    if pinned_files.commands_ran():
        try:
            await deliveries.settle()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[finish_guard] settling delivered files failed: %s", exc, exc_info=True)
    if not file_ids:
        return False
    delivered, failed = await deliveries.deliver(file_ids)
    for item in failed:
        logger.warning("[finish_guard] %s not delivered: %s", item["file_id"], item["error"])
    return bool(delivered)
