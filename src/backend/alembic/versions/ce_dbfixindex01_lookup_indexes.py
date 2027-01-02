"""Index the foreign keys and dates that deletions and nightly checks look rows up by.

Without them deleting a chat, a task or an agent, and the nightly inspection, read whole tables.

Revision ID: ce_dbfixindex01
Revises: ce_fixknowledge01
Create Date: 2026-12-26
"""

from alembic import op

from core.foundation.db.upgrades.concurrent_indexes import create_indexes, drop_indexes

revision = "ce_dbfixindex01"
down_revision = "ce_fixknowledge01"
branch_labels = None
depends_on = None

_INDEXES = (
    ("idx_chat_runs_completed_at", "chat_runs", ["completed_at"], {}),
    ("ix_chat_compaction_checkpoint", "chat_compaction_states", ["active_checkpoint_id"], {}),
    ("ix_pa_session_work_item", "personal_session_operations", ["work_item_id"], {}),
    ("ix_pa_assignment_agent", "personal_assignments", ["agent_id"], {}),
)


def upgrade() -> None:
    create_indexes(op, _INDEXES)


def downgrade() -> None:
    drop_indexes(op, [(name, table) for name, table, *_ in _INDEXES])
