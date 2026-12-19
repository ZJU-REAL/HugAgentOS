"""Shared SQLite/SQLAlchemy DDL inspection and in-place schema repair helpers."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Callable, Iterator, Sequence

import sqlalchemy as sa
from sqlalchemy import inspect
from sqlalchemy.engine import Connection, Engine


@contextmanager
def connection_scope(bind: Engine | Connection) -> Iterator[Connection]:
    if isinstance(bind, Connection):
        yield bind
        return
    with bind.begin() as connection:
        yield connection


def table_names(connection: Connection) -> set[str]:
    return set(inspect(connection).get_table_names())


def column_names(connection: Connection, table: str) -> set[str]:
    return {item["name"] for item in inspect(connection).get_columns(table)}


def index_and_unique_names(connection: Connection, table: str) -> set[str]:
    inspector = inspect(connection)
    names = {item.get("name") for item in inspector.get_unique_constraints(table)}
    names |= {item.get("name") for item in inspector.get_indexes(table)}
    return {n for n in names if n}


def ensure_columns(
    connection: Connection,
    specs: Sequence[tuple[str, str, str]],
    *,
    tables: set[str] | None = None,
) -> list[str]:
    """Add missing columns via ``ALTER TABLE ... ADD COLUMN``; return ``table.column`` list."""
    present = tables if tables is not None else table_names(connection)
    added: list[str] = []
    cache: dict[str, set[str]] = {}
    for table, column, ddl in specs:
        if table not in present:
            continue
        existing = cache.setdefault(table, column_names(connection, table))
        if column not in existing:
            connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
            existing.add(column)
            added.append(f"{table}.{column}")
    return added


def ensure_unique_index(
    connection: Connection,
    table: str,
    index_name: str,
    columns_sql: str,
) -> bool:
    """Create a unique index if no index or unique constraint shares ``index_name``."""
    if index_name in index_and_unique_names(connection, table):
        return False
    connection.exec_driver_sql(f"CREATE UNIQUE INDEX {index_name} ON {table} ({columns_sql})")
    return True


def patch_sqlite_table_ddl(
    connection: Connection,
    table: str,
    transform: Callable[[str], str | None],
) -> bool:
    """Rewrite a SQLite table's ``sqlite_master.sql`` in place and bump ``schema_version``."""
    if connection.dialect.name != "sqlite":
        return False
    row = connection.exec_driver_sql(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    if not row or not row[0]:
        return False
    old_sql = row[0]
    new_sql = transform(old_sql)
    if new_sql is None or new_sql == old_sql:
        return False
    connection.exec_driver_sql("PRAGMA writable_schema=ON")
    try:
        connection.exec_driver_sql(
            "UPDATE sqlite_master SET sql=? WHERE type='table' AND name=?", (new_sql, table)
        )
        version = connection.exec_driver_sql("PRAGMA schema_version").scalar()
        connection.exec_driver_sql(f"PRAGMA schema_version = {int(version) + 1}")
    finally:
        connection.exec_driver_sql("PRAGMA writable_schema=OFF")
    return True


def alembic_ops(connection: Connection):
    """Build an Alembic ``Operations`` handle bound to ``connection``."""
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    return Operations(MigrationContext.configure(connection))


def autoload_table_getter(connection: Connection):
    """Return ``(table_name_set, get_table)`` that caches reflected ``sa.Table`` objects."""
    names = table_names(connection)
    metadata = sa.MetaData()
    cache: dict[str, sa.Table] = {}

    def get_table(name: str) -> sa.Table | None:
        if name not in names:
            return None
        if name not in cache:
            cache[name] = sa.Table(name, metadata, autoload_with=connection)
        return cache[name]

    return names, get_table
