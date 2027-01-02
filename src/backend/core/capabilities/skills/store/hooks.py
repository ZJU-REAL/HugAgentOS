"""Publish skills on background threads, after the commits ``core.foundation.db.skill_writes`` reports."""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor

from core.capabilities.skills.store import publish

logger = logging.getLogger(__name__)

# Tests that do not exercise publication turn this off (tests/conftest.py), so no
# background thread touches a database a test is tearing down.
RUNNING = True

# Publications after commits and full repairs run on separate threads, so a long
# first-deploy repair never delays an edited skill. Threads start on first use.
_publisher = ThreadPoolExecutor(max_workers=1, thread_name_prefix="skill-publish")
_repairer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="skill-reconcile")
_executor_guard = threading.Lock()
_pending: set[Future] = set()
_repairs: set[Future] = set()


def submit(skill_ids=None, *, wait: bool = False) -> Future | None:
    """Queue a publication; ``None`` repairs every skill (``wait``: even if another
    process is repairing, run after it rather than skip)."""
    if not RUNNING or not publish.enabled():
        return None
    ids = None if skill_ids is None else sorted(set(skill_ids))
    if ids == []:
        return None
    if ids is None:
        future = _repairer.submit(_run, lambda: publish.reconcile(wait=wait))
    else:
        future = _publisher.submit(_run, lambda: publish.sync(ids))
    with _executor_guard:
        _pending.add(future)
        if ids is None:
            _repairs.add(future)
    future.add_done_callback(_discard)
    return future


def _discard(future: Future) -> None:
    with _executor_guard:
        _pending.discard(future)
        _repairs.discard(future)


def _run(job):
    try:
        return job()
    except Exception as exc:  # noqa: BLE001 - reconcile repairs a failed publication
        logger.warning("skill_store_background_publish_failed: %s", exc)
        return 0


_RECONCILE_INTERVAL_S = 600.0
_reconciler: threading.Thread | None = None


def start_reconciling(interval: float = _RECONCILE_INTERVAL_S) -> None:
    """Repair published skills now and then every ``interval`` seconds.

    Publication after each commit is the normal path; this catches a write whose
    publication failed or whose process died before it ran. Across processes
    only one runs it at a time (``publish.reconcile`` takes a lock).
    """
    global _reconciler
    with _executor_guard:
        if _reconciler is not None:
            return

        def loop():
            while True:
                with _executor_guard:
                    repairing = bool(_repairs)
                if not repairing:  # a repair slower than the interval is not queued twice
                    submit(None)
                time.sleep(interval)

        _reconciler = threading.Thread(target=loop, name="skill-reconcile-timer", daemon=True)
        _reconciler.start()


def drain(timeout: float = 60.0) -> None:
    """Wait for queued publications (tests, shutdown)."""
    with _executor_guard:
        futures = list(_pending)
    for future in futures:
        future.result(timeout=timeout)
