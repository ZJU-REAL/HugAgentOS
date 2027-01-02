"""Message sequence numbers and the single-writer rule for early community databases.

The enterprise chain adds these in ``compact01`` / ``harness65seq`` / ``runjrnl01``. The community
chain never had a revision for them: a database built before they existed got the plain columns
from the schema reconciler, which can neither fill ``chat_seq`` nor add constraints. ``ce_0020``,
the last revision that reconciles, calls this once. Every step looks at what is there.
"""

from __future__ import annotations

import sqlalchemy as sa
from core.foundation.db.upgrades._sqlite_ddl import (
    column_names,
    index_and_unique_names,
    is_nullable,
)

_STATUS_CHECK = "chat_runs_status_check"
_STATUSES = (
    "status IN ('pending', 'running', 'needs_attention', 'completed', 'failed', 'cancelled')"
)
_WRITER_CHECK = "chat_runs_writer_slot_check"
_WRITER_UNIQUE = "uq_chat_runs_writer_slot"
_SEQUENCE_UNIQUE = "uq_chat_messages_chat_seq"


def _number_messages(bind) -> None:
    """Continue each chat's numbering in message order, then move its cursor past the end."""
    bind.execute(
        sa.text(
            "WITH numbered AS ("
            " SELECT m.message_id, row_number() OVER ("
            "  PARTITION BY m.chat_id ORDER BY m.created_at, m.message_id"
            " ) + COALESCE((SELECT MAX(o.chat_seq) FROM chat_messages o WHERE o.chat_id = m.chat_id), 0)"
            " AS seq FROM chat_messages m WHERE m.chat_seq IS NULL"
            ") UPDATE chat_messages SET chat_seq = ("
            " SELECT seq FROM numbered WHERE numbered.message_id = chat_messages.message_id"
            ") WHERE chat_seq IS NULL"
            if bind.dialect.name == "sqlite"
            else "UPDATE chat_messages SET chat_seq = numbered.seq FROM ("
            " SELECT m.message_id, row_number() OVER ("
            "  PARTITION BY m.chat_id ORDER BY m.created_at, m.message_id"
            " ) + COALESCE(top.seq, 0) AS seq FROM chat_messages m LEFT JOIN ("
            "  SELECT chat_id, MAX(chat_seq) AS seq FROM chat_messages GROUP BY chat_id"
            " ) top ON top.chat_id = m.chat_id WHERE m.chat_seq IS NULL"
            ") numbered WHERE numbered.message_id = chat_messages.message_id"
        )
    )
    top = (
        "(SELECT MAX(m.chat_seq) + 1 FROM chat_messages m WHERE m.chat_id = chat_sessions.chat_id)"
    )
    bind.execute(
        sa.text(f"UPDATE chat_sessions SET next_message_seq = {top} WHERE next_message_seq < {top}")
    )


def upgrade_chat_sequences(op) -> None:
    bind = op.get_bind()
    if "chat_seq" not in column_names(bind, "chat_messages"):
        op.add_column("chat_messages", sa.Column("chat_seq", sa.BigInteger(), nullable=True))
    _number_messages(bind)
    unique = _SEQUENCE_UNIQUE not in index_and_unique_names(bind, "chat_messages")
    nullable = is_nullable(bind, "chat_messages", "chat_seq")
    if unique or nullable:
        with op.batch_alter_table("chat_messages") as batch:
            if nullable:
                batch.alter_column("chat_seq", existing_type=sa.BigInteger(), nullable=False)
            if unique:
                batch.create_unique_constraint(_SEQUENCE_UNIQUE, ["chat_id", "chat_seq"])
    op.create_index(
        "ix_chat_messages_unsequenced", "chat_messages", ["chat_seq"], if_not_exists=True
    )


def upgrade_run_constraints(op) -> None:
    bind = op.get_bind()
    checks = {c["name"]: c["sqltext"] for c in sa.inspect(bind).get_check_constraints("chat_runs")}
    outdated = "needs_attention" not in checks.get(_STATUS_CHECK, "")
    writer = _WRITER_CHECK not in checks
    unique = _WRITER_UNIQUE not in index_and_unique_names(bind, "chat_runs")
    if not (outdated or writer or unique):
        return
    with op.batch_alter_table("chat_runs") as batch:
        if outdated:
            if _STATUS_CHECK in checks:
                batch.drop_constraint(_STATUS_CHECK, type_="check")
            batch.create_check_constraint(_STATUS_CHECK, _STATUSES)
        if writer:
            batch.create_check_constraint(
                _WRITER_CHECK, "writer_slot IS NULL OR writer_slot = 'main'"
            )
        if unique:
            batch.create_unique_constraint(_WRITER_UNIQUE, ["chat_id", "writer_slot"])
