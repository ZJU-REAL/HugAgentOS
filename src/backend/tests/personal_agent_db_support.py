"""Shared SQLite/SessionLocal helpers for personal_agent tests."""

from __future__ import annotations

from tests.db_support import file_engine, memory_engine, patch_session_local, session_factory

PA_GUARDS_MODULE = "personal_agent.tasks.guards"


def patch_pa_db(monkeypatch, factory, *extra_modules):
    """Patch ``core.db.engine.SessionLocal``, ``personal_agent.tasks.guards.SessionLocal``, and extra modules."""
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
