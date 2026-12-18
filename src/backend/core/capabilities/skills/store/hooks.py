"""Publish a skill after any committed database write to it, whoever wrote it.

Every ORM write to ``admin_skills`` passes ``before_flush`` (row writes) or
``do_orm_execute`` (bulk statements). The touched ids are published once the
transaction commits, on a background worker so the writer does not wait for
object storage; a rollback publishes nothing. Writes that bypass the ORM report
their ids with ``write.rewritten``, and ``publish.reconcile`` repairs anything missed.
"""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor

from sqlalchemy import event
from sqlalchemy.orm import Session

from core.db.capability_revision import _table_name

logger = logging.getLogger(__name__)

_IDS = "_skill_store_ids"
_ALL = "_skill_store_all"
_COMMITTED = "_skill_store_committed"
_TABLE = "admin_skills"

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
    from core.capabilities.skills.store import publish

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


def queue(session, skill_ids) -> None:
    """Publish ``skill_ids`` when ``session``'s transaction commits (writes the
    flush hook cannot see, such as Core statements)."""
    session.info.setdefault(_IDS, set()).update(skill_ids)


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


def _skill_ids(objects) -> set[str]:
    return {str(o.skill_id) for o in objects if _table_name(o) == _TABLE and getattr(o, "skill_id", None)}


@event.listens_for(Session, "before_flush")
def _collect(session, _flush_context, _instances) -> None:
    touched = _skill_ids(session.new) | _skill_ids(session.deleted) | _skill_ids(
        o for o in session.dirty if _table_name(o) == _TABLE and session.is_modified(o))
    if touched:
        session.info.setdefault(_IDS, set()).update(touched)


@event.listens_for(Session, "do_orm_execute")
def _collect_bulk(state) -> None:
    if not (state.is_update or state.is_delete):
        return
    mapper = state.bind_mapper
    if mapper is not None and mapper.local_table.name == _TABLE:
        state.session.info[_ALL] = True


@event.listens_for(Session, "after_commit")
def _committed(session) -> None:
    session.info[_COMMITTED] = True


@event.listens_for(Session, "after_rollback")
def _rolled_back(session) -> None:
    session.info[_COMMITTED] = False


@event.listens_for(Session, "after_transaction_end")
def _publish(session, transaction) -> None:
    """Publish once the outermost transaction ends committed.

    Savepoints commit and roll back inside it; only the outer outcome counts. A
    rolled-back savepoint may leave ids of rows it did not change, which only
    costs a no-op publication.
    """
    if transaction.parent is not None:
        return
    committed = session.info.pop(_COMMITTED, False)
    ids = session.info.pop(_IDS, None)
    everything = session.info.pop(_ALL, False)
    if not committed:
        return
    if everything:
        submit(None, wait=True)
    elif ids:
        submit(ids)
