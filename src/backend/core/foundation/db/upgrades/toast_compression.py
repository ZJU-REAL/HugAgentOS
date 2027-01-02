"""lz4 instead of pglz for the JSON columns that hold whole conversations (PostgreSQL only).

A run writes its model-facing history before the first event and again when it ends; for
megabyte values the compressor is most of that write. lz4 is several times faster at about the
same size. The setting only affects values written afterwards: the change rewrites no rows, and
values already stored stay readable whatever the setting.

Shared by the EE and CE migrations (``toastlz401`` / ``ce_0059``).
"""

from __future__ import annotations

import sqlalchemy as sa

_LARGE_JSON_COLUMNS = (
    ("chat_runs", "recovery_snapshot"),
    ("chat_messages", "model_steps"),
    ("chat_messages", "tool_calls"),
    ("tool_call_logs", "tool_result"),
)


def _set_compression(conn: sa.engine.Connection, method: str) -> None:
    for table, column in _LARGE_JSON_COLUMNS:
        conn.execute(sa.text(f"ALTER TABLE {table} ALTER COLUMN {column} SET COMPRESSION {method}"))


def use_lz4(conn: sa.engine.Connection) -> bool:
    """Switch the large columns to lz4; False when this server cannot (not PostgreSQL 14+ with lz4)."""
    if conn.dialect.name != "postgresql":
        return False
    supported = conn.execute(
        sa.text(
            "SELECT 'lz4' = ANY(enumvals) FROM pg_settings WHERE name = 'default_toast_compression'"
        )
    ).scalar()
    if not supported:
        return False
    _set_compression(conn, "lz4")
    return True


def use_server_default(conn: sa.engine.Connection) -> None:
    """Undo :func:`use_lz4`; servers without the setting never had it applied."""
    if conn.dialect.name == "postgresql" and conn.dialect.server_version_info >= (14,):
        _set_compression(conn, "default")
