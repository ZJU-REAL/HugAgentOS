"""Compatibility upgrades for no-Docker local SQLite databases.

Keep these repairs additive and rollback-compatible: an older desktop release
must still be able to write to the database while an installer is rolling back.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from typing import Any

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

from core.db._sqlite_ddl import (
    ensure_columns,
    index_and_unique_names,
    table_names,
)

logger = logging.getLogger(__name__)


_SEQUENCE_KEY = "uq_chat_messages_chat_seq"
# Partial index holding only messages without a sequence (declared on ChatMessage). SQLite
# keeps it current for every writer, including a rollback release that never heard of it, so
# it is empty in steady state and makes "is anything left to repair?" one index lookup
# instead of a scan of every message.
_UNSEQUENCED = "ix_chat_messages_unsequenced"


def _chat_message_index_names(connection) -> set[str]:
    inspector = inspect(connection)
    names = {item.get("name") for item in inspector.get_unique_constraints("chat_messages")}
    return names | {item.get("name") for item in inspector.get_indexes("chat_messages")}


def _create_unsequenced_index(connection) -> None:
    """Build the probe index as the model declares it, ahead of the metadata reconciler:
    the probe below runs before the reconciler would add it."""
    from core.db.models.chat import ChatMessage

    (index,) = (item for item in ChatMessage.__table__.indexes if item.name == _UNSEQUENCED)
    index.create(bind=connection)


def _chat_sequences_need_repair(connection, report: dict[str, list[str]]) -> bool:
    """True when the repair has never completed here or a message still lacks its sequence.

    The unique sequence key is what a completed repair (or a database built from the current
    models) leaves behind. Where only the probe index is missing it is built here, without
    the full repair: a database built by ``create_all`` or by an earlier release then pays
    one index build, not a rewrite of every chat's cursor.
    """
    names = _chat_message_index_names(connection)
    if _SEQUENCE_KEY not in names:
        return True
    if _UNSEQUENCED not in names:
        _create_unsequenced_index(connection)
        report["indexes"].append(_UNSEQUENCED)
    # Keyed on chat_seq itself so the planner searches the (empty) partial index rather than
    # scanning a covering index that leads with chat_id.
    return connection.exec_driver_sql(
        "SELECT 1 FROM chat_messages WHERE chat_seq IS NULL LIMIT 1"
    ).first() is not None


def reconcile_local_chat_sequences(bind: Engine) -> dict[str, list[str]]:
    """Add and backfill durable chat sequence columns for legacy local DBs.

    ``chat_messages.chat_seq`` intentionally remains physically nullable.  The
    current ORM always allocates it, while nullable storage lets an older
    rollback target continue inserting messages.  Every newer startup repairs
    any NULL rows before serving traffic and a unique index protects assigned
    values.  In the steady state (nothing unsequenced) a start reads one empty
    partial index and writes nothing.
    """

    report: dict[str, list[str]] = {"columns": [], "backfills": [], "indexes": []}
    with bind.begin() as connection:
        inspector = inspect(connection)
        tables = set(inspector.get_table_names())
        if not {"chat_sessions", "chat_messages"}.issubset(tables):
            return report

        session_columns = {
            item["name"] for item in inspector.get_columns("chat_sessions")
        }
        if "next_message_seq" not in session_columns:
            connection.exec_driver_sql(
                "ALTER TABLE chat_sessions "
                "ADD COLUMN next_message_seq BIGINT NOT NULL DEFAULT 1"
            )
            report["columns"].append("chat_sessions.next_message_seq")

        inspector = inspect(connection)
        message_columns = {
            item["name"] for item in inspector.get_columns("chat_messages")
        }
        if "chat_seq" not in message_columns:
            # See the docstring: nullable is deliberate for installer rollback
            # compatibility with releases that know nothing about chat_seq.
            connection.exec_driver_sql(
                "ALTER TABLE chat_messages ADD COLUMN chat_seq BIGINT"
            )
            report["columns"].append("chat_messages.chat_seq")

        if not report["columns"] and not _chat_sequences_need_repair(connection, report):
            return report

        allocated_by_chat: dict[str, int] = defaultdict(int)
        for row in connection.execute(
            text(
                "SELECT chat_id, COALESCE(MAX(chat_seq), 0) AS max_seq "
                "FROM chat_messages GROUP BY chat_id"
            )
        ).mappings():
            allocated_by_chat[str(row["chat_id"])] = int(row["max_seq"] or 0)

        # Preserve a cursor that may already be ahead of MAX(chat_seq), e.g. if
        # messages were deleted after allocation.
        for row in connection.execute(
            text("SELECT chat_id, next_message_seq FROM chat_sessions")
        ).mappings():
            chat_id = str(row["chat_id"])
            allocated_by_chat[chat_id] = max(
                allocated_by_chat[chat_id], int(row["next_message_seq"] or 1) - 1
            )

        updates: list[dict[str, Any]] = []
        for row in connection.execute(
            text(
                "SELECT message_id, chat_id FROM chat_messages "
                "WHERE chat_seq IS NULL "
                "ORDER BY chat_id, created_at, message_id"
            )
        ).mappings():
            chat_id = str(row["chat_id"])
            allocated_by_chat[chat_id] += 1
            updates.append(
                {
                    "message_id": row["message_id"],
                    "chat_seq": allocated_by_chat[chat_id],
                }
            )
        if updates:
            connection.execute(
                text(
                    "UPDATE chat_messages SET chat_seq = :chat_seq "
                    "WHERE message_id = :message_id"
                ),
                updates,
            )
            report["backfills"].append(f"chat_messages.chat_seq:{len(updates)}")

        connection.exec_driver_sql(
            "UPDATE chat_sessions "
            "SET next_message_seq = CASE "
            "WHEN next_message_seq > COALESCE(("
            "SELECT MAX(chat_messages.chat_seq) + 1 FROM chat_messages "
            "WHERE chat_messages.chat_id = chat_sessions.chat_id"
            "), 1) THEN next_message_seq "
            "ELSE COALESCE(("
            "SELECT MAX(chat_messages.chat_seq) + 1 FROM chat_messages "
            "WHERE chat_messages.chat_id = chat_sessions.chat_id"
            "), 1) END"
        )

        names = _chat_message_index_names(connection)
        if _SEQUENCE_KEY not in names:
            connection.exec_driver_sql(
                f"CREATE UNIQUE INDEX {_SEQUENCE_KEY} ON chat_messages (chat_id, chat_seq)"
            )
            report["indexes"].append(_SEQUENCE_KEY)
        if _UNSEQUENCED not in names:
            _create_unsequenced_index(connection)
            report["indexes"].append(_UNSEQUENCED)

    for values in report.values():
        values.sort()
    return report


_TASK_NUMBER_COLUMNS = (
    # ``task_no`` stays physically nullable for rollback compatibility.
    ("chat_runs", "task_no", "VARCHAR(32)"),
    ("chat_runs", "subtask_seq", "INTEGER NOT NULL DEFAULT 0"),
    ("subagent_call_logs", "task_no", "VARCHAR(64)"),
    ("subagent_call_logs", "child_seq", "INTEGER NOT NULL DEFAULT 0"),
)
_TASK_NO_UNIQUE = "uq_chat_runs_task_no"


def _sorted_report(report: dict[str, list[str]]) -> dict[str, list[str]]:
    for values in report.values():
        values.sort()
    return report


def _task_numbers_pending(connection, tables: set[str]) -> bool:
    """True when ``backfill_task_numbers`` has a row to number: a run without a number, or a
    sub-agent call without one whose run exists. Both probes read the NULL range of an index on
    ``task_no``, so an up-to-date database is not scanned."""
    if connection.exec_driver_sql(
        "SELECT 1 FROM chat_runs WHERE task_no IS NULL LIMIT 1"
    ).first() is not None:
        return True
    if "subagent_call_logs" not in tables:
        return False
    return connection.exec_driver_sql(
        "SELECT 1 FROM subagent_call_logs AS log WHERE log.task_no IS NULL "
        "AND log.message_id IS NOT NULL AND EXISTS ("
        "SELECT 1 FROM chat_runs AS run WHERE run.message_id = log.message_id) LIMIT 1"
    ).first() is not None


def reconcile_local_task_numbers(bind: Engine) -> dict[str, list[str]]:
    """Add, backfill and protect task numbers on a legacy local database.

    Mirrors the CE revision ``ce_0036`` for databases that never run Alembic. It must run
    before the metadata reconciler, which refuses to add the model's non-null ``task_no``
    to a populated table. Safe on a database a failed upgrade already half-created
    (``task_number_counters`` present, columns missing) and on every later start, which
    reads the whole run history only when a row still lacks its number.
    """
    from core.db.task_number_migration import backfill_task_numbers

    report: dict[str, list[str]] = {"columns": [], "backfills": [], "indexes": []}
    with bind.begin() as connection:
        tables = table_names(connection)
        if "chat_runs" not in tables:
            return report  # fresh database: create_all builds the current schema
        report["columns"].extend(ensure_columns(connection, _TASK_NUMBER_COLUMNS, tables=tables))
        connection.exec_driver_sql(
            "CREATE TABLE IF NOT EXISTS task_number_counters ("
            "day VARCHAR(8) NOT NULL, last_seq INTEGER NOT NULL, PRIMARY KEY (day))"
        )

        # A counters table created just now must learn every number already handed out.
        if (report["columns"] or "task_number_counters" not in tables
                or _task_numbers_pending(connection, tables)):
            counts = backfill_task_numbers(connection)
            for name, count in counts.items():
                if count:
                    report["backfills"].append(f"task_no.{name}:{count}")

        if _TASK_NO_UNIQUE not in index_and_unique_names(connection, "chat_runs"):
            duplicate = connection.exec_driver_sql(
                "SELECT task_no FROM chat_runs WHERE task_no IS NOT NULL "
                "GROUP BY task_no HAVING COUNT(*) > 1 LIMIT 1"
            ).first()
            if duplicate is None:
                connection.exec_driver_sql(f"CREATE UNIQUE INDEX {_TASK_NO_UNIQUE} ON chat_runs (task_no)")
                report["indexes"].append(_TASK_NO_UNIQUE)
            else:
                logger.warning("chat_runs.task_no has duplicates (%s); unique index skipped", duplicate[0])
    return _sorted_report(report)
