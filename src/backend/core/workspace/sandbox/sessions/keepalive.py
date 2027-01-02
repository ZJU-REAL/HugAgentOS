"""Sandbox session keepalive for long-running workflows.

An agent can stream model output past the idle threshold without a single sandbox call, and
the idle reaper would then reclaim its session mid-run. Callers start a keepalive task for
that phase and cancel it in their ``finally``.
"""

from __future__ import annotations

import asyncio
import logging

import core.workspace.sandbox as sandbox
from core.foundation.config.settings import settings

logger = logging.getLogger(__name__)


def start_session_keepalive(session_id: str) -> asyncio.Task:
    """Spawn a task that periodically marks ``session_id`` as active; the caller cancels it.

    A touch may be a no-op: the session can be created later in the phase.
    """

    async def _run() -> None:
        touch = sandbox.get_sandbox_provider().touch_session
        # Four times per idle window, never faster than the server-side renew rate limit (60s).
        interval = max(60.0, settings.sandbox.idle_ttl_s / 4)
        while True:
            await asyncio.sleep(interval)
            try:
                await touch(session_id)
            except Exception as exc:  # noqa: BLE001 - keepalive must never kill the caller
                logger.debug("session keepalive touch(%s) failed: %s", session_id, exc)

    return asyncio.create_task(_run())
