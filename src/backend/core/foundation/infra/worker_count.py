"""How many uvicorn workers this deployment may actually run.

A backend process has one event loop and one GIL, so serving from several processes
is the only way to use more than one core — but it is only correct when nothing the
request path depends on lives *inside* one of those processes. Three things can, and
each is a hard veto because none of them degrades gracefully:

* ``SESSION_STORE=memory`` — a login handled by worker A is invisible to worker
  B, so a browser is randomly signed out on roughly ``1 - 1/N`` of its requests.
* No Redis — the per-run SSE event log falls back to an in-process buffer
  (:mod:`core.runs.events.store`), and so does the mutex behind
  :mod:`core.foundation.infra.concurrency.leader`, so neither would cross a process boundary.
* ``DEPLOY_PROFILE=local`` — the no-Docker desktop profile hosts MCP and sandbox
  sidecars as child processes of the backend; N parents would start N copies.

The list is the whole contract: anything the request path keeps in process has to
appear here or be made shareable, as the sandbox session table was (a chat bound to a
container purely in memory got one container per worker, and each worker's idle reaper
judged from its own half of the traffic; :mod:`core.workspace.sandbox.sessions.registry` now
keeps the binding in :mod:`core.foundation.infra.ephemeral`).

So ``WEB_CONCURRENCY`` is a ceiling, not an instruction: whatever cares about the
process count must read :func:`resolve`, not the variable. The entrypoint sizes
``--workers`` from it, but ``cli.py`` and ``api.app.main`` call ``uvicorn.run`` in
process, where nothing exported the resolved value.

Each worker also brings its own database pool, which :func:`core.foundation.db.engine.thread_budget`
derives from ``WORKER_THREADS`` (anyio's limiter) and the event loop's executor. Postgres
therefore needs ``max_connections >= resolve() * (pool_size + overflow)`` for the backend alone.
"""

from __future__ import annotations

import os

from core.foundation.config.local_mode import local_mode_enabled
from core.foundation.config.settings import settings
from core.foundation.infra.logging import get_logger
from core.foundation.infra.redis import redis_configured

logger = get_logger(__name__)


def requested() -> int:
    """The worker count the operator asked for, via uvicorn's own variable."""
    try:
        return max(1, int(os.getenv("WEB_CONCURRENCY", "1")))
    except ValueError:
        return 1


def vetoes() -> list[str]:
    """Why this deployment cannot serve from more than one process, if it cannot."""
    reasons = []
    if settings.session.store_type == "memory":
        reasons.append("SESSION_STORE=memory (sessions would not be shared between workers)")
    if not redis_configured():
        reasons.append("no REDIS_URL (the run event log and the leader lease stay in-process)")
    if local_mode_enabled():
        reasons.append("DEPLOY_PROFILE=local (sidecars are children of the backend process)")
    return reasons


def resolve() -> int:
    """The number of workers it is safe to start here."""
    count = requested()
    return 1 if count > 1 and vetoes() else count


if __name__ == "__main__":  # invoked by the entrypoint to size `--workers`
    # Announced here rather than inside ``resolve``: this runs once, at boot, in the one
    # place an operator reads. A silent clamp would look like the setting did nothing.
    asked, effective = requested(), resolve()
    if effective < asked:
        logger.warning(
            "startup_worker_count_clamped",
            requested=asked,
            effective=effective,
            reasons="; ".join(vetoes()),
        )
    print(effective)
