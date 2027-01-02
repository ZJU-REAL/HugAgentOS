"""Order an account's file operations and grant reads against its permission changes.

A transaction-scoped database lock: its holder keeps a transaction open and other requests
for the account wait on it. A permission change holds it from closing the account's
sandboxes until its commit, so a grant read under the lock never falls in between. Sandbox
creation, mount checks and controller requests run without it; only the grant read before a
newly bound sandbox's first use takes it (``core.workspace.sandbox.spaces.mounts.authorized_grants``).
"""

from __future__ import annotations
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from functools import wraps
import hashlib
import threading

from fastapi import HTTPException
from sqlalchemy import text

from core.foundation.config import settings as config
from core.foundation.db import engine as db_engine
from core.workspace.files import edition


def space_lock(identity, *, engine=None):
    return space_locks([identity], engine=engine)


@contextmanager
def space_locks(identities, *, engine=None):
    """Hold several accounts' locks at once, on one database connection however many there are.

    They are taken in one order everywhere, so two callers with overlapping accounts cannot
    wait for each other."""
    if engine is None:
        engine = db_engine.engine
    keys = sorted({int.from_bytes(hashlib.sha256(("space:" + identity).encode()).digest()[:8],
                                  "big", signed=True) for identity in identities})
    if engine.dialect.name == "postgresql":
        with engine.begin() as connection:
            connection.execute(text("SET LOCAL lock_timeout = '30s'"))
            for key in keys:
                connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})
            yield
        return
    held = []
    try:
        for key in keys:
            with process_state().local_guard:
                lock = process_state().local_locks.setdefault((str(engine.url), key), threading.Lock())
            if not lock.acquire(timeout=30):
                raise HTTPException(503, "文件权限正在更新，请重试")
            held.append(lock)
        yield
    finally:
        for lock in reversed(held):
            lock.release()


def revoke_sandboxes(actor):
    edition.revoke_computers(actor)
    if config.settings.sandbox.provider != "opensandbox":
        return
    from opensandbox.config.connection_sync import ConnectionConfigSync
    from opensandbox.models.sandboxes import SandboxFilter
    from opensandbox.sync.manager import SandboxManagerSync
    manager = SandboxManagerSync.create(ConnectionConfigSync(
        domain=config.settings.sandbox.opensandbox_domain,
        api_key=config.settings.sandbox.opensandbox_api_key or None,
        request_timeout=timedelta(seconds=30),
    ))
    try:
        ids = set()
        page = 1
        while True:
            result = manager.list_sandbox_infos(SandboxFilter(
                metadata={"hugagent-owner": "backend", "hugagent-user-id": actor},
                page=page, page_size=200,
            ))
            for info in result.sandbox_infos:
                metadata = info.metadata or {}
                if metadata.get("hugagent-owner") != "backend" or metadata.get("hugagent-user-id") != actor:
                    raise RuntimeError("Controller returned an unrelated sandbox")
                ids.add(info.id)
            if not result.pagination.has_next_page:
                break
            page += 1
        for sandbox_id in ids:
            try:
                manager.kill_sandbox(sandbox_id)
            except Exception as exc:
                if getattr(exc, "status_code", None) != 404:
                    raise
    except Exception as exc:
        raise HTTPException(503, "无法关闭已有文件挂载，权限未更新") from exc
    finally:
        manager.close()


def authorized_operation(method):
    @wraps(method)
    def run(self, *args, **kwargs):
        with space_lock(self.actor, engine=self.db.get_bind()):
            self.db.expire_all()
            return method(self, *args, **kwargs)
    return run


@dataclass
class LeasesState:
    local_guard: object = field(default_factory=threading.Lock)
    local_locks: object = field(default_factory=dict)


_STATE = LeasesState()


def process_state() -> LeasesState:
    return _STATE
