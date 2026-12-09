"""Index chat runs by (user_id, created_at) and (user_id, status) for the sidebar's run probe.

``GET /v1/chats/active-runs?recent_seconds=N`` asks which of a user's runs started in
the last N seconds. Only ``user_id`` was indexed, so the database visited every run the
user ever had to read its ``created_at``.

Revision ID: ce_0054
Revises: ce_0053
"""

from alembic import op

revision = "ce_0054"
down_revision = "ce_0053"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("idx_chat_runs_user_created", "chat_runs", ["user_id", "created_at"])
    op.create_index("idx_chat_runs_user_status", "chat_runs", ["user_id", "status"])


def downgrade() -> None:
    op.drop_index("idx_chat_runs_user_status", table_name="chat_runs")
    op.drop_index("idx_chat_runs_user_created", table_name="chat_runs")
