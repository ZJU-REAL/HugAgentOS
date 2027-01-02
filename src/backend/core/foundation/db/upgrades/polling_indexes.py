"""Indexes for the queries that background loops and open pages repeat (PostgreSQL only).

Every backend process polls for pending work every 0.3 to 10 seconds: journal entries to write,
channel messages to deliver, commands whose lease ran out. Those rows are a handful in tables
that only grow, and without an index on exactly them each poll read the whole table. SQLite is
left out: it cannot match a partial index to a predicate with bound values.

Shared by the EE and CE migrations (``pollidx01`` / ``ce_0060``). The models declare the same
indexes, for databases created from them.
"""

from __future__ import annotations

import sqlalchemy as sa

_POLLING_INDEXES = (
    # personal_agent.workspace.file_memory.drain, every 3 s
    (
        "ix_chat_messages_pa_journal",
        "chat_messages",
        "created_at, message_id",
        "((metadata -> 'personal_file_memory') ->> 'status') = 'pending'",
    ),
    # personal_agent.channels: deliver_pending / recall_pending, every 3 s
    (
        "ix_chat_messages_pa_outbox",
        "chat_messages",
        "chat_seq",
        "((metadata -> 'channel_delivery') ->> 'status') IN ('pending', 'sending')",
    ),
    (
        "ix_chat_messages_pa_recall",
        "chat_messages",
        "message_id",
        "((metadata -> 'channel_placeholder') ->> 'status') = 'recall'",
    ),
    # the Personal Agent router's claim, every 0.3 s; its session watch, every 10 s
    ("ix_pa_front_turn_live", "personal_front_turns", "agent_id", "status = 'running'"),
    (
        "ix_pa_session_started",
        "personal_session_operations",
        "created_at",
        "operation = 'chat.send' AND status = 'completed'",
    ),
    # core.workspace.sandbox.commands.store: pending_recovery every second, the per-user count per command
    (
        "ix_command_tasks_live_lease",
        "command_tasks",
        "lease_until",
        "status IN ('starting', 'running')",
    ),
    ("ix_command_tasks_live_user", "command_tasks", "user_id", "status IN ('starting', 'running')"),
    # the idle automation scheduler, every 3 s
    (
        "ix_scheduled_task_runs_live",
        "scheduled_task_runs",
        "started_at",
        "status IN ('pending', 'running')",
    ),
    # features.workbench: ``id LIKE 'prefix:%'`` every 2 s per open page. The primary key sorts by
    # the database's language rules, which cannot serve a prefix search.
    ("ix_content_blocks_id_prefix", "content_blocks", "id varchar_pattern_ops", None),
)


def create_polling_indexes(conn: sa.engine.Connection) -> None:
    if conn.dialect.name != "postgresql":
        return
    for name, table, columns, predicate in _POLLING_INDEXES:
        where = f" WHERE {predicate}" if predicate else ""
        conn.execute(sa.text(f"CREATE INDEX IF NOT EXISTS {name} ON {table} ({columns}){where}"))


def drop_polling_indexes(conn: sa.engine.Connection) -> None:
    for name, *_ in _POLLING_INDEXES:
        conn.execute(sa.text(f"DROP INDEX IF EXISTS {name}"))
