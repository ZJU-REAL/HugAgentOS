"""Indexes dropped because no query needs them, and how to bring them back.

Shared by the EE and CE migrations (``indexslim01`` / ``ce_0058``) and by the one-time SQLite
repair (``core.foundation.db.upgrades.data_repair``), which stands in for alembic on desktop databases.

Two kinds:

* GIN indexes on JSON columns no query searches with a containment operator (JSON is searched
  through a text cast). ``tool_calls`` was the costly one: every flush of a running message
  re-indexed all of its tool results. SQLite has no GIN, so there the same declaration built a
  btree holding a second copy of each document.
* Single-column indexes that are the leading column of a wider index on the same table, which
  serves the same lookups.
"""

from __future__ import annotations

import sqlalchemy as sa

# (index, table, column, GIN predicate or None for a btree). Present in every database.
_RETIRED = (
    ("idx_chat_messages_tool_calls_gin", "chat_messages", "tool_calls", "tool_calls IS NOT NULL"),
    ("idx_chat_sessions_metadata_gin", "chat_sessions", "metadata", ""),
    ("idx_kb_documents_metadata_gin", "kb_documents", "metadata", ""),
    ("idx_chat_messages_chat_id", "chat_messages", "chat_id", None),
    ("idx_chat_sessions_user_id", "chat_sessions", "user_id", None),
    ("idx_chat_runs_user_id", "chat_runs", "user_id", None),
    ("idx_artifacts_user_id", "artifacts", "user_id", None),
    ("idx_kb_documents_kb_id", "kb_documents", "kb_id", None),
    ("idx_kb_chunks_kb_id", "kb_chunks", "kb_id", None),
    ("ix_tool_call_logs_sandbox_id", "tool_call_logs", "sandbox_id", None),
    # EE only: CE has no audit_logs table.
    ("idx_audit_logs_user_id", "audit_logs", "user_id", None),
    ("ix_audit_logs_sandbox_id", "audit_logs", "sandbox_id", None),
)
# The same columns as their unique constraint, column for column.
_RETIRED_DUPLICATES = (
    ("idx_chat_messages_chat_seq", "chat_messages", ("chat_id", "chat_seq")),
    ("idx_chat_run_operations_run_seq", "chat_run_operations", ("run_id", "operation_seq")),
)
# Declared on the models only, so the EE migration chain never created them: they exist in
# databases built from the models (CE and SQLite).
_RETIRED_MODEL_SCHEMA = tuple(
    (f"ix_{table}_{column}", table, column, None)
    for table in ("tool_call_logs", "subagent_call_logs", "skill_call_logs")
    for column in ("chat_id", "user_id")
)


def drop_retired_indexes(conn: sa.engine.Connection) -> None:
    """Drop every retired index this database has."""
    names = [entry[0] for entry in (*_RETIRED, *_RETIRED_DUPLICATES, *_RETIRED_MODEL_SCHEMA)]
    for name in names:
        conn.execute(sa.text(f"DROP INDEX IF EXISTS {name}"))


def restore_retired_indexes(conn: sa.engine.Connection, *, model_schema: bool) -> None:
    """Recreate the retired indexes (``model_schema``: including the models-only ones)."""
    tables = set(sa.inspect(conn).get_table_names())
    postgres = conn.dialect.name == "postgresql"
    for name, table, column, predicate in (
        *_RETIRED,
        *(_RETIRED_MODEL_SCHEMA if model_schema else ()),
    ):
        if table not in tables:
            continue
        gin = postgres and predicate is not None
        conn.execute(
            sa.text(
                f"CREATE INDEX IF NOT EXISTS {name} ON {table} {'USING gin ' if gin else ''}({column})"
                + (f" WHERE {predicate}" if gin and predicate else "")
            )
        )
    for name, table, columns in _RETIRED_DUPLICATES:
        if table in tables:
            conn.execute(
                sa.text(f"CREATE INDEX IF NOT EXISTS {name} ON {table} ({', '.join(columns)})")
            )
