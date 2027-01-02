"""Relax NOT NULL on columns the ORM no longer writes."""

from __future__ import annotations

import logging
import re

from core.foundation.db.upgrades._sqlite_ddl import patch_sqlite_table_ddl, table_names
from sqlalchemy import MetaData, inspect
from sqlalchemy.engine import Connection

logger = logging.getLogger(__name__)

_TABLE_CONSTRAINT = re.compile(r"^(CONSTRAINT|PRIMARY|UNIQUE|CHECK|FOREIGN)\b", re.IGNORECASE)
_NOT_NULL = re.compile(r"\s+NOT\s+NULL\b", re.IGNORECASE)


def _split_definitions(body: str) -> list[str]:
    """Split a CREATE TABLE body on top-level commas (outside parentheses and quotes)."""
    parts, depth, quote, start = [], 0, "", 0
    for index, char in enumerate(body):
        if quote:
            if char == quote:
                quote = ""
        elif char in "\"'`[":
            quote = "]" if char == "[" else char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "," and depth == 0:
            parts.append(body[start:index])
            start = index + 1
    parts.append(body[start:])
    return parts


def _column_name(definition: str) -> str:
    text = definition.strip()
    if text[:1] in '"`[':
        closing = "]" if text[0] == "[" else text[0]
        end = text.find(closing, 1)
        return text[1:end] if end > 0 else ""
    return text.split(None, 1)[0] if text else ""


def drop_not_null_sql(create_sql: str, column: str) -> str | None:
    """``create_sql`` with NOT NULL removed from ``column``'s definition, or None."""
    open_at, close_at = create_sql.find("("), create_sql.rfind(")")
    if open_at < 0 or close_at <= open_at:
        return None
    parts = _split_definitions(create_sql[open_at + 1 : close_at])
    for index, part in enumerate(parts):
        if _TABLE_CONSTRAINT.match(part.strip()) or _column_name(part).lower() != column.lower():
            continue
        if re.search(r"\bON\s+CONFLICT\b", part, re.IGNORECASE):
            return None
        relaxed, count = _NOT_NULL.subn("", part)
        if count != 1:
            return None
        parts[index] = relaxed
        return create_sql[: open_at + 1] + ",".join(parts) + create_sql[close_at:]
    return None


def _relax_sqlite(connection: Connection, table: str, column: str) -> bool:
    if not patch_sqlite_table_ddl(connection, table, lambda sql: drop_not_null_sql(sql, column)):
        return False
    still_required = any(
        item[1] == column and item[3]
        for item in connection.exec_driver_sql(f'PRAGMA table_info("{table}")')
    )
    if still_required:
        raise RuntimeError(f"Could not relax NOT NULL on {table}.{column}")
    return True


def relax_orphan_not_null_columns(connection: Connection, metadata: MetaData) -> list[str]:
    """Make leftover NOT NULL columns without a default nullable; return ``table.column``s."""
    dialect = connection.dialect.name
    if dialect not in ("sqlite", "postgresql"):
        return []
    preparer = connection.dialect.identifier_preparer
    present = table_names(connection)
    relaxed: list[str] = []
    for name, table in sorted(metadata.tables.items()):
        if name not in present:
            continue
        inspector = inspect(connection)
        modelled = {column.name for column in table.columns}
        primary = set(inspector.get_pk_constraint(name).get("constrained_columns") or [])
        for item in inspector.get_columns(name):
            column = item["name"]
            if (
                column in modelled
                or column in primary
                or item["nullable"]
                or item.get("default") is not None
                or item.get("computed")
                or item.get("identity")
            ):
                continue
            if dialect == "sqlite":
                if not _relax_sqlite(connection, name, column):
                    logger.warning(
                        "Leftover NOT NULL column %s.%s left as is: its definition could not be edited safely",
                        name,
                        column,
                    )
                    continue
            else:
                connection.exec_driver_sql(
                    f"ALTER TABLE {preparer.format_table(table)} "
                    f"ALTER COLUMN {preparer.quote(column)} DROP NOT NULL"
                )
            relaxed.append(f"{name}.{column}")
    return relaxed
