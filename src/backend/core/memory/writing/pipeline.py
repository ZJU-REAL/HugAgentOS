"""Admission of a finished turn to the memory outbox.

The request is a committed row before :func:`schedule_post_response_tasks` returns; the worker is
only woken, and finds the row again after a restart.
"""

from __future__ import annotations

import logging

from core.foundation.config.settings import settings
from core.memory import outbox
from core.memory.context import MemoryContext
from core.memory.outbox.settlement_port import memory_settlement

logger = logging.getLogger(__name__)


def schedule_post_response_tasks(
    ctx: MemoryContext,
    user_message: str,
    assistant_message: str,
) -> None:
    """Durably admit post-response memory work, then kick a worker.

    **Must be a sync function**; callers do not await. The database insert is
    intentionally synchronous so an immediate process exit cannot lose the
    accepted write request.

    Four gates (skip if any fails — defensive checks so nothing is mistakenly
    written even if an upper layer forgets):
    1. `settings.memory.layered_enabled`: master switch for the layered architecture (deployment-level)
    2. `settings.memory.enabled`: global mem0 switch (deployment-level)
    3. `ctx.write_enabled`: **whether the user explicitly consented to writes** (user-level, default False)
    4. `user_message / assistant_message / user_id` are non-empty
    """
    if not (settings.memory.layered_enabled and settings.memory.enabled):
        _report_settlement(ctx)
        return
    if not ctx.write_enabled:
        logger.debug("[memory_pipeline] skip: user write_enabled=False (user=%s)", ctx.user_id)
        _report_settlement(ctx)
        return
    if not (user_message and assistant_message and ctx.user_id):
        _report_settlement(ctx)
        return

    try:
        outbox.enqueue_pipeline_job(ctx, user_message, assistant_message)
    except Exception:
        logger.exception("[memory_pipeline] durable outbox admission failed")
        _report_settlement(ctx, failed=True)
        return

    # Admission has already committed.  A closed event loop or a worker wakeup
    # failure cannot turn a durable request into a failed evolution outcome;
    # the polling worker will recover the row after restart.
    try:
        outbox.kick_outbox_drain()
    except Exception:
        logger.debug("[memory_pipeline] outbox wakeup skipped", exc_info=True)


def _report_settlement(ctx: MemoryContext, *, failed: bool = False) -> None:
    """Settle a turn that never reached the outbox, so it wrote no memories.

    Called on **every** early exit: the turn's card is held open until this
    arrives, and a silent skip would leave it waiting on the watchdog. An empty
    list settles the turn to "nothing happened", which draws no card at all.
    """
    message_id = getattr(ctx, "message_id", None)
    if not message_id:
        return
    try:
        memory_settlement().report_writes(message_id, items=[], failed=failed)
    except Exception as exc:  # noqa: BLE001 - settlement must never break writes
        logger.debug("[memory_pipeline] settlement report skipped: %s", exc)
