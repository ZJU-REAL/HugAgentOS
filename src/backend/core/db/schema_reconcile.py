"""Small, dialect-aware schema reconciliation helpers.

This module is intentionally edition-neutral.  CE uses it to recover databases
that were stamped with an early baseline revision whose physical schema varies
with the version that originally created it.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Mapping, Optional, Tuple

from sqlalchemy import Column, Computed, MetaData, inspect
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.schema import CreateColumn

from core.db._sqlite_ddl import (
    column_names,
    connection_scope,
    patch_sqlite_table_ddl,
    table_names,
)
from core.db.orphan_columns import relax_orphan_not_null_columns

logger = logging.getLogger(__name__)

SchemaItem = Tuple[str, str]


def _patch_projects_kind_constraint_sqlite(connection: Connection) -> bool:
    """Relax the legacy ``kind = 'personal'`` check to allow desktop ``local``."""
    return patch_sqlite_table_ddl(
        connection,
        "projects",
        lambda sql: sql.replace("CHECK (kind = 'personal')", "CHECK (kind IN ('personal', 'local'))"),
    )


def _patch_file_edit_constraints_sqlite(connection: Connection) -> list[str]:
    """Upgrade desktop checks without rewriting file bytes or credential rows."""
    if connection.dialect.name != "sqlite":
        return []
    patched: list[str] = []
    if patch_sqlite_table_ddl(
        connection,
        "artifacts",
        lambda sql: re.sub(r"CHECK\s*\(\s*size_bytes\s*>\s*0\s*\)", "CHECK (size_bytes >= 0)", sql, flags=re.IGNORECASE),
    ):
        patched.append("artifacts")

    def _patch_api_keys(old_sql: str) -> str | None:
        if not {"agent_id", "project_id"}.issubset(column_names(connection, "user_api_keys")):
            return None
        if "ck_user_api_keys_single_scope" in old_sql:
            return None
        if connection.exec_driver_sql(
            "SELECT count(*) FROM user_api_keys WHERE agent_id IS NOT NULL AND project_id IS NOT NULL"
        ).scalar():
            raise RuntimeError("Cannot upgrade API credentials with conflicting resource scopes")
        if not old_sql.rstrip().endswith(")"):
            raise RuntimeError("Unsupported SQLite credential table definition")
        return (
            old_sql.rstrip()[:-1]
            + ", CONSTRAINT ck_user_api_keys_single_scope CHECK (agent_id IS NULL OR project_id IS NULL))"
        )

    if patch_sqlite_table_ddl(connection, "user_api_keys", _patch_api_keys):
        patched.append("user_api_keys")
    return patched


def _server_default(table_name: str, column: Column, defaults: Mapping[SchemaItem, Any]) -> Any:
    if column.server_default is not None and column.computed is None:
        return column.server_default.arg
    return defaults.get((table_name, column.name))


def _columns_without_safe_default(
    connection: Connection,
    metadata: MetaData,
    present: set[str],
    defaults: Mapping[SchemaItem, Any],
) -> list[str]:
    """Missing non-null columns of existing tables that cannot be added safely."""
    unsafe: list[str] = []
    for table_name, table in metadata.tables.items():
        if table_name not in present:
            continue
        existing = column_names(connection, table_name)
        for column in table.columns:
            if (
                column.name not in existing
                and not column.nullable
                and _server_default(table_name, column, defaults) is None
            ):
                unsafe.append(f"{table_name}.{column.name}")
    return sorted(unsafe)


def reconcile_metadata_schema(
    bind: Engine | Connection,
    metadata: MetaData,
    *,
    bootstrap_server_defaults: Optional[Mapping[SchemaItem, Any]] = None,
) -> dict[str, list[str]]:
    """Create missing tables, columns, and indexes from ``metadata``."""
    defaults = dict(bootstrap_server_defaults or {})
    report: dict[str, list[str]] = {
        "tables": [], "columns": [], "indexes": [],
        "constraints": [], "skipped_indexes": [], "relaxed_columns": [],
    }
    with connection_scope(bind) as connection:
        before_tables = table_names(connection)
        unsafe = _columns_without_safe_default(connection, metadata, before_tables, defaults)
        if unsafe:
            raise RuntimeError(
                "Cannot safely add non-null column without a server default: "
                + ", ".join(unsafe)
                + ". Add a server default, a bootstrap default, or a startup repair "
                "that adds and backfills it before the reconciler runs."
            )
        metadata.create_all(bind=connection, checkfirst=True)
        after_tables = table_names(connection)
        report["tables"] = sorted(after_tables - before_tables)

        if _patch_projects_kind_constraint_sqlite(connection):
            report["constraints"].append("projects.ck_projects_kind_personal")

        for table_name, table in metadata.tables.items():
            if table_name not in after_tables:
                continue
            existing_columns = column_names(connection, table_name)
            for column in table.columns:
                if column.name in existing_columns:
                    continue
                server_default = _server_default(table_name, column, defaults)
                generated = []
                if column.computed is not None:
                    generated.append(Computed(
                        column.computed.sqltext,
                        persisted=False if connection.dialect.name == "sqlite" else column.computed.persisted,
                    ))
                migration_column = Column(
                    column.name, column.type, *generated,
                    nullable=column.nullable, server_default=server_default,
                )
                column_sql = str(CreateColumn(migration_column).compile(dialect=connection.dialect))
                qualified_table = connection.dialect.identifier_preparer.format_table(table)
                connection.exec_driver_sql(f"ALTER TABLE {qualified_table} ADD COLUMN {column_sql}")
                report["columns"].append(f"{table_name}.{column.name}")

            existing_indexes = _index_names(connection, table_name)
            for index in sorted(table.indexes, key=lambda item: item.name or ""):
                if not index.name or index.name in existing_indexes:
                    continue
                try:
                    with connection.begin_nested():
                        index.create(bind=connection, checkfirst=True)
                except SQLAlchemyError as error:
                    logger.error("Skipping index %s: %s", index.name, error)
                    report["skipped_indexes"].append(index.name)
                    continue
                # ddl_if(dialect=...) 的索引在别的方言上 create 是空操作，不能算“补建”。
                if index.name in _index_names(connection, table_name):
                    report["indexes"].append(index.name)

        report["constraints"].extend(_patch_file_edit_constraints_sqlite(connection))
        report["relaxed_columns"] = relax_orphan_not_null_columns(connection, metadata)

    for values in report.values():
        values.sort()
    return report


def _index_names(connection, table_name: str) -> set[str]:
    return {
        item["name"]
        for item in inspect(connection).get_indexes(table_name)
        if item.get("name")
    }
