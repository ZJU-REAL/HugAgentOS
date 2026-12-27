"""A throwaway PostgreSQL database for tests of what SQLite cannot show.

Opt in with TEST_POSTGRES_URL pointing at a disposable server whose user may create databases.
"""

import os
import uuid
from contextlib import contextmanager

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url


@contextmanager
def fresh_database():
    """The URL of an empty database, dropped at the end; skips without TEST_POSTGRES_URL."""
    server = os.getenv("TEST_POSTGRES_URL")
    if not server:
        pytest.skip("TEST_POSTGRES_URL is not set")
    name = "test_" + uuid.uuid4().hex[:12]
    admin = create_engine(server, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f"CREATE DATABASE {name}"))
    try:
        yield make_url(server).set(database=name).render_as_string(hide_password=False)
    finally:
        with admin.connect() as connection:
            connection.execute(text(f"DROP DATABASE {name} WITH (FORCE)"))
        admin.dispose()


@contextmanager
def engine_for(kind, tmp_path):
    """An engine on an empty ``sqlite`` file or ``postgresql`` database."""
    if kind == "postgresql":
        with fresh_database() as url:
            engine = create_engine(url)
            try:
                yield engine
            finally:
                engine.dispose()
        return
    engine = create_engine(
        f"sqlite:///{tmp_path / 'fresh.db'}", connect_args={"check_same_thread": False, "timeout": 20}
    )
    try:
        yield engine
    finally:
        engine.dispose()
