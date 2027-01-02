"""Turn JSON ``null`` stored in JSON columns into SQL NULL.

``JSONType`` used to store a Python ``None`` as JSON ``null``, which ``IS NULL`` does not find.
Shared by the EE and CE migrations and by the one-time SQLite repair. Mandatory columns are left
alone. Safe to run again, and to resume after an interruption.
"""

from __future__ import annotations

import sqlalchemy as sa
from core.foundation.db.engine import Base

# Rows updated per transaction.
_BATCH_ROWS = 2000
_FOUND = "json_null_rows"


def _nullable_json_columns(bind) -> dict[str, tuple[list[str], list[str]]]:
    """``{table: (primary key, columns)}``: the ``JSONType`` columns that exist and may be NULL."""
    inspector = sa.inspect(bind)
    present = set(inspector.get_table_names())
    found = {}
    for table in Base.metadata.sorted_tables:
        wanted = {
            column.name
            for column in table.columns
            if isinstance(column.type, sa.JSON)
            and column.type.none_as_null
            and column.computed is None
        }
        if not wanted or table.name not in present:
            continue
        columns = [
            item["name"]
            for item in inspector.get_columns(table.name)
            if item["nullable"] and item["name"] in wanted
        ]
        key = inspector.get_pk_constraint(table.name)["constrained_columns"]
        if columns and key:
            found[table.name] = (key, columns)
    return found


def clear_json_nulls(bind) -> dict[str, int]:
    """Clean every table; returns the rows changed per table.

    On PostgreSQL call it on an autocommitting connection: each batch then releases its row locks.
    """
    quote = bind.dialect.identifier_preparer.quote
    postgres = bind.dialect.name == "postgresql"
    changed: dict[str, int] = {}
    for table, (key, columns) in _nullable_json_columns(bind).items():
        clean = _clear_postgres if postgres else _clear_sqlite
        count = clean(
            bind, quote(table), [quote(name) for name in key], [quote(name) for name in columns]
        )
        if count:
            changed[table] = count
    return changed


def _clear_sqlite(bind, table, _key, columns) -> int:
    return sum(
        bind.exec_driver_sql(f"UPDATE {table} SET {column} = NULL WHERE {column} = 'null'").rowcount
        for column in columns
    )


def _clear_postgres(bind, table, key, columns) -> int:
    # The size is read without fetching the document, so whole conversations are never loaded.
    def is_null(column):
        return f"CASE WHEN pg_column_size(m.{column}) <= 16 THEN m.{column}::text = 'null' ELSE false END"

    # One read of the table finds the rows; the updates then go by primary key.
    bind.exec_driver_sql(f"DROP TABLE IF EXISTS pg_temp.{_FOUND}")
    bind.exec_driver_sql(
        f"CREATE TEMP TABLE {_FOUND} AS SELECT row_number() OVER () AS n, {', '.join(key)} "
        f"FROM {table} m WHERE {' OR '.join(map(is_null, columns))}"
    )
    total = bind.exec_driver_sql(f"SELECT count(*) FROM {_FOUND}").scalar()
    if total:
        bind.exec_driver_sql(f"CREATE INDEX ON {_FOUND} (n)")
        bind.exec_driver_sql(f"ANALYZE {_FOUND}")
    values = ", ".join(
        f"{column} = CASE WHEN {is_null(column)} THEN NULL ELSE m.{column} END"
        for column in columns
    )
    match = " AND ".join(f"m.{name} = f.{name}" for name in key)
    for start in range(0, total, _BATCH_ROWS):
        bind.exec_driver_sql(
            f"UPDATE {table} m SET {values} FROM {_FOUND} f "
            f"WHERE f.n > {start} AND f.n <= {start + _BATCH_ROWS} AND {match}"
        )
    bind.exec_driver_sql(f"DROP TABLE {_FOUND}")
    return total
