"""Build and drop indexes on busy tables without blocking their writers (Alembic only).

``CREATE INDEX CONCURRENTLY`` has two traps this module closes. A build that is killed leaves an
invalid index behind, which ``IF NOT EXISTS`` then takes for a finished one: it is never used
yet every write still maintains it. And the build waits for older transactions without holding
up anyone, so the migration's short ``lock_timeout`` must not end it.
"""

from __future__ import annotations

from contextlib import contextmanager

import sqlalchemy as sa


@contextmanager
def without_lock_timeout(bind):
    """Lift the migration's lock timeout for the index builds inside (PostgreSQL, autocommit)."""
    if bind.dialect.name != "postgresql":
        yield
        return
    before = bind.scalar(sa.text("SELECT current_setting('lock_timeout')"))
    bind.execute(sa.text("SET lock_timeout = 0"))
    try:
        yield
    finally:
        bind.execute(sa.text("SELECT set_config('lock_timeout', :value, false)"), {"value": before})


@contextmanager
def unhurried(op):
    """An autocommit block for index builds, without the migration's lock timeout."""
    with op.get_context().autocommit_block():
        bind = op.get_bind()
        with without_lock_timeout(bind):
            yield bind


def is_invalid(bind, name: str) -> bool:
    """An interrupted concurrent build left the index: it exists but checks and serves nothing."""
    if bind.dialect.name != "postgresql":
        return False
    return bool(
        bind.scalar(
            sa.text("SELECT NOT indisvalid FROM pg_index WHERE indexrelid = to_regclass(:name)"),
            {"name": name},
        )
    )


def create_indexes(op, indexes) -> None:
    """Create each ``sa.Index``-like ``(name, table, columns, options)`` that is missing or broken."""
    with unhurried(op):
        build_indexes(op, indexes)


def build_indexes(op, indexes) -> None:
    """``create_indexes`` for a caller already outside the migration's transaction."""
    bind = op.get_bind()
    for name, table, columns, options in indexes:
        if is_invalid(bind, name):
            op.drop_index(name, table_name=table, postgresql_concurrently=True)
        op.create_index(
            name, table, columns, if_not_exists=True, postgresql_concurrently=True, **options
        )


def drop_indexes(op, names) -> None:
    """Drop each ``(name, table)`` that exists."""
    with unhurried(op):
        for name, table in names:
            op.drop_index(name, table_name=table, if_exists=True, postgresql_concurrently=True)
