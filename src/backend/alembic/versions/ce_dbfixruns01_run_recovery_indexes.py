"""Indexes for run recovery: held writer slots, leases of a run, the latest runs of a task.

Revision ID: ce_dbfixruns01
Revises: ce_identity01
Create Date: 2026-12-26
"""

import sqlalchemy as sa
from alembic import op
from core.foundation.db.upgrades.concurrent_indexes import unhurried

revision = "ce_dbfixruns01"
down_revision = "ce_identity01"
branch_labels = None
depends_on = None

_INDEXES = (
    # core.runs.ownership.release_abandoned_writers, every 15 s: a handful of rows
    ("idx_chat_runs_held_writer", "chat_runs", "updated_at", " WHERE writer_slot IS NOT NULL"),
    # Deleting a run (a chat, a user) cascades to its leases.
    ("idx_tool_effect_leases_run", "tool_effect_leases", "run_id", ""),
    # The latest runs of each task; replaces the index on task_id alone.
    ("idx_scheduled_task_runs_task_recent", "scheduled_task_runs", "task_id, started_at DESC, run_id DESC", ""),
)
_REPLACED = "idx_scheduled_task_runs_task_id"


def upgrade() -> None:
    conn = op.get_bind()
    postgresql = conn.dialect.name == "postgresql"
    concurrently = " CONCURRENTLY" if postgresql else ""
    with unhurried(op):
        conn = op.get_bind()
        for name, table, columns, where in _INDEXES:
            if not sa.inspect(conn).has_table(table):
                continue
            # An interrupted concurrent build leaves an unusable index that IF NOT EXISTS keeps.
            if postgresql and conn.execute(
                sa.text("SELECT 1 FROM pg_index WHERE indexrelid = to_regclass(:name) AND NOT indisvalid"),
                {"name": name},
            ).first():
                conn.execute(sa.text(f"DROP INDEX CONCURRENTLY IF EXISTS {name}"))
            conn.execute(sa.text(f"CREATE INDEX{concurrently} IF NOT EXISTS {name} ON {table} ({columns}){where}"))
        conn.execute(sa.text(f"DROP INDEX{concurrently} IF EXISTS {_REPLACED}"))


def downgrade() -> None:
    conn = op.get_bind()
    if sa.inspect(conn).has_table("scheduled_task_runs"):
        conn.execute(sa.text(f"CREATE INDEX IF NOT EXISTS {_REPLACED} ON scheduled_task_runs (task_id)"))
    for name, *_ in _INDEXES:
        conn.execute(sa.text(f"DROP INDEX IF EXISTS {name}"))
