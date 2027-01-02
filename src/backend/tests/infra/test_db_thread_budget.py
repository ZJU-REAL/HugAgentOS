"""The connection pool and the thread limits come from one budget, and DB work runs in it."""

import asyncio
import os
import threading

import anyio.to_thread
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from core.foundation.db import engine, threads
from tests.db_support import share_factory


def test_postgres_engine_takes_its_pool_from_the_budget():
    import subprocess
    import sys
    from pathlib import Path

    probe = (
        "from core.foundation.db import engine as e; b = e.thread_budget(); "
        "assert e.engine.pool.size() == b.pool_size == 7 + b.background_threads, e.engine.pool.size(); "
        "assert e.engine.pool._max_overflow == b.overflow"
    )
    env = {
        **os.environ,
        # Creating the engine never connects, so no server is needed.
        "DATABASE_URL": "postgresql://u:p@127.0.0.1:1/db",
        "WORKER_THREADS": "7",
        "DB_POOL_SIZE": "500",  # retired: must have no effect
    }
    backend_root = Path(engine.__file__).resolve().parents[2]
    result = subprocess.run(
        [sys.executable, "-c", probe], cwd=backend_root, env=env, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr[-2000:]


async def test_apply_thread_budget_sizes_both_thread_pools():
    limiter = anyio.to_thread.current_default_thread_limiter()
    before = limiter.total_tokens
    loop = asyncio.get_running_loop()
    try:
        threads.apply_thread_budget()
        budget = engine.thread_budget()
        assert limiter.total_tokens == budget.request_threads
        assert loop._default_executor._max_workers == budget.background_threads
    finally:
        limiter.total_tokens = before


async def test_run_db_and_run_in_session_leave_the_event_loop_and_close_the_session(monkeypatch):
    database = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    share_factory(monkeypatch, sessionmaker(bind=database))
    loop_thread = threading.get_ident()
    seen = []

    def query(db, value):
        seen.append((threading.get_ident(), db))
        found = db.execute(text("SELECT :v"), {"v": value}).scalar()
        if value is None:
            raise LookupError("boom")
        return found

    assert await threads.run_in_session(query, 7) == 7
    with pytest.raises(LookupError):
        await threads.run_in_session(query, None)
    for thread, session in seen:
        assert thread != loop_thread
        # The session is closed before the result comes back: nothing is pinned.
        assert not session.in_transaction()
    assert await threads.run_db(threading.get_ident) != loop_thread


def test_startup_applies_the_budget_before_any_other_step():
    from api import lifecycle

    first = lifecycle._startup_steps()[0]
    assert first[0] is lifecycle._startup_thread_budget
    assert first[3] == lifecycle._ALL_ROLES and first[4] == lifecycle._PER_WORKER
