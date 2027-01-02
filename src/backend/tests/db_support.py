"""Point the sessions async code opens at a test's database.

Async routes and workers never take ``Depends(get_db)``; their database steps
run through ``core.foundation.db.threads.run_in_session``, which opens
``core.foundation.db.engine.SessionLocal``. A test that overrides ``get_db`` overrides
this too, so both kinds of route see the same data.
"""

from sqlalchemy.orm import sessionmaker


class _Borrowed:
    """The test's session, handed out as if new; closing it leaves the test's copy open."""

    def __init__(self, session):
        self._session = session

    def __enter__(self):
        return self._session

    def __exit__(self, *exc):
        return False

    def close(self):
        pass

    def __getattr__(self, name):
        return getattr(self._session, name)


def empty_all_tables(engine):
    """Delete every row, children first. Commits stay real, so the code under test sees an
    ordinary Engine-bound session (``db.get_bind()`` is the engine, as in production)."""
    from core.foundation.db.engine import Base

    tables = list(reversed(Base.metadata.sorted_tables))
    with engine.begin() as connection:
        if engine.dialect.name == "postgresql":
            connection.exec_driver_sql(
                "TRUNCATE " + ", ".join(f'"{t.name}"' for t in tables) + " RESTART IDENTITY CASCADE")
        else:
            for table in tables:
                connection.execute(table.delete())
            # AUTOINCREMENT counters restart too, as they did when each test rebuilt the schema.
            if connection.exec_driver_sql(
                    "SELECT 1 FROM sqlite_master WHERE name = 'sqlite_sequence'").first():
                connection.exec_driver_sql("DELETE FROM sqlite_sequence")


def share_session(monkeypatch, session):
    """Every step reuses the test's own session, left open like the ``get_db`` override."""
    monkeypatch.setattr("core.foundation.db.engine.SessionLocal", lambda: _Borrowed(session))


def share_factory(monkeypatch, factory):
    """Every step opens its own session from the test's factory."""
    monkeypatch.setattr("core.foundation.db.engine.SessionLocal", factory)


def share_bind(monkeypatch, bind):
    """Every step opens its own session on the test's engine."""
    share_factory(monkeypatch, sessionmaker(bind=bind))


# ---------------------------------------------------------------------------
# Test databases. Most tests want "a fresh SQLite with every table, and the
# code under test opening its sessions on it"; these build exactly that.
# ---------------------------------------------------------------------------

def memory_engine(*, tables=None):
    """An in-memory SQLite shared by every thread (one StaticPool connection), schema created."""
    from sqlalchemy import create_engine
    from sqlalchemy.pool import StaticPool

    from core.foundation.db.engine import Base

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=tables)
    return engine


def file_engine(path, *, tables=None, timeout=None):
    """A SQLite file database, schema created: for code that needs a connection per thread."""
    from sqlalchemy import create_engine

    from core.foundation.db.engine import Base

    connect_args = {"check_same_thread": False}
    if timeout is not None:
        connect_args["timeout"] = timeout
    engine = create_engine(f"sqlite:///{path}", connect_args=connect_args)
    Base.metadata.create_all(engine, tables=tables)
    return engine


def session_factory(engine):
    """Sessions that keep loaded attributes after commit, like the app's SessionLocal."""
    return sessionmaker(bind=engine, expire_on_commit=False)


def patch_session_local(monkeypatch, factory, *modules):
    """Point ``core.foundation.db.engine.SessionLocal`` and each module's own ``SessionLocal`` at ``factory``.

    ``modules`` are module objects or dotted module paths that did
    ``from core.foundation.db.engine import SessionLocal`` and so hold their own reference.
    """
    share_factory(monkeypatch, factory)
    for module in modules:
        if isinstance(module, str):
            monkeypatch.setattr(module + ".SessionLocal", factory)
        else:
            monkeypatch.setattr(module, "SessionLocal", factory)
    return factory


def memory_session(*, tables=None, monkeypatch=None, patch_modules=()):
    """Context manager yielding a fresh in-memory SQLite Session and disposing on exit."""
    from contextlib import contextmanager

    @contextmanager
    def _cm():
        engine = memory_engine(tables=tables)
        factory = session_factory(engine)
        if monkeypatch is not None:
            patch_session_local(monkeypatch, factory, *patch_modules)
        session = factory()
        try:
            yield session
        finally:
            session.close()
            engine.dispose()

    return _cm()
