"""Shared SQLite/SessionLocal helpers for personal_agent tests."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

from tests.db_support import file_engine, memory_engine, patch_session_local, session_factory

PA_GUARDS_MODULE = "personal_agent.tasks.guards"


def patch_pa_db(monkeypatch, factory, *extra_modules):
    """Patch ``core.foundation.db.engine.SessionLocal``, ``personal_agent.tasks.guards.SessionLocal``, and extra modules."""
    return patch_session_local(monkeypatch, factory, PA_GUARDS_MODULE, *extra_modules)


def pa_memory_factory(monkeypatch, *extra_modules):
    """Create an in-memory SQLite session factory and patch personal_agent DB modules."""
    engine = memory_engine()
    factory = session_factory(engine)
    patch_pa_db(monkeypatch, factory, *extra_modules)
    return engine, factory


def pa_file_factory(monkeypatch, path, *extra_modules, timeout=None):
    """Create a file-backed SQLite session factory and patch personal_agent DB modules."""
    engine = file_engine(path, timeout=timeout)
    factory = session_factory(engine)
    patch_pa_db(monkeypatch, factory, *extra_modules)
    return engine, factory


@contextmanager
def migration(filename):
    """The revision in ``filename`` with its ``op`` bound to an empty in-memory SQLite: ``(module, connection)``."""
    import importlib.util

    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import create_engine

    spec = importlib.util.spec_from_file_location(
        "personal_migration", Path(__file__).resolve().parents[3] / filename
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    engine = create_engine("sqlite://")
    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        yield module, conn
    engine.dispose()
