"""Cross-worker revision for capability configuration: MCP servers, skills, profiles, prompts.

Any ORM or session write to a watched table moves one revision row at its commit
(:mod:`core.foundation.db.revisions.revision_commit`). Each API worker compares it before serving its
cached MCP config or capability catalog, so a committed change is visible on the
next lookup instead of after a TTL.

Agent profiles and the prompt pool share this revision: they change only on rare
admin or release writes, and one revision keeps a single once-a-second
observation per process, at the price of one extra MCP/catalog refresh.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Generic, Hashable, Optional, TypeVar

from core.foundation.db import engine as db_engine
from core.foundation.db.revisions import config_revision, revision_commit
from core.foundation.db.revisions.revision_commit import Watch

REVISION_KEY = "capability_config_revision"
_UPDATED_BY = "capability_config"
_WATCHED_TABLES = (
    "admin_mcp_servers",
    "admin_skills",
    "evolution_agent_profiles",
    "prompt_pool_versions",
    "prompt_pool_active",
    "prompt_pool_kinds",
)
_CHECK_INTERVAL_S = 1.0

_T = TypeVar("_T")

_lock = threading.Lock()
_observed: tuple[float, Optional[str]] = (0.0, None)


def read_revision(db) -> str:
    return config_revision.read_revision(db, REVISION_KEY)


def current_revision() -> Optional[str]:
    """The revision, read at most once a second per process because several caches
    consult it on every chat turn (None if unreadable)."""
    global _observed
    now = time.monotonic()
    checked_at, value = _observed
    if now - checked_at < _CHECK_INTERVAL_S:
        return value
    with _lock:
        checked_at, value = _observed
        if now - checked_at < _CHECK_INTERVAL_S:
            return value
        try:
            with db_engine.SessionLocal() as db:
                value = read_revision(db)
        except Exception:  # noqa: BLE001 - unreadable revision: callers fall back to their TTL
            value = None
        _observed = (now, value)
        return value


def _expire_observed() -> None:
    global _observed
    _observed = (0.0, _observed[1])


class RevisionMemo(Generic[_T]):
    """Values computed once per revision token; a different token drops them all.

    The token is usually :func:`current_revision`. Read it before computing, so a
    write landing during the computation leaves an older token behind and the
    next call recomputes. A None token (unreadable revision) is never cached.
    Failures propagate and are never cached, nor is a value ``keep`` rejects.
    """

    def __init__(self, keep: Callable[[_T], bool] = lambda _value: True) -> None:
        self._keep = keep
        self._lock = threading.Lock()
        self._revision: Any = None
        self._values: dict[Hashable, _T] = {}

    def get(self, revision: Any, key: Hashable, compute: Callable[[], _T]) -> _T:
        if revision is None:
            return compute()
        with self._lock:
            if self._revision == revision and key in self._values:
                return self._values[key]
        value = compute()
        if self._keep(value):
            with self._lock:
                if self._revision != revision:
                    self._revision, self._values = revision, {}
                self._values[key] = value
        return value


def mark_on_commit(session) -> None:
    """Move the revision when ``session`` commits, for writes the watch below
    cannot see (statements on a ``Connection``, rows of shared tables)."""
    revision_commit.mark(session, REVISION_KEY, _UPDATED_BY)


revision_commit.watch(REVISION_KEY, _UPDATED_BY, {table: Watch() for table in _WATCHED_TABLES})

# This worker's own write is visible to its next lookup immediately.
revision_commit.after_commit(REVISION_KEY, _expire_observed)
