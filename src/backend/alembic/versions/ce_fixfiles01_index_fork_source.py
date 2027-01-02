"""Index the chat a branch was made from.

Deleting a chat asks which branches still show its uploads (``core.chat.operations.attachment_snapshots``);
the answer sits in ``chat_sessions.metadata`` and took a read of every user's chats. PostgreSQL
only, built ``CONCURRENTLY`` so chats are never blocked. A build that was interrupted leaves an
invalid index behind, which the next run replaces.

Revision ID: ce_fixfiles01
Revises: ce_chatstate01
Create Date: 2026-12-26
"""

import sqlalchemy as sa
from alembic import op
from core.foundation.db.upgrades.concurrent_indexes import unhurried

revision = "ce_fixfiles01"
down_revision = "ce_chatstate01"
branch_labels = None
depends_on = None

_NAME = "ix_chat_sessions_fork_source"


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    with unhurried(op):
        conn = op.get_bind()
        valid = conn.execute(
            sa.text("SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(:name)"), {"name": _NAME}
        ).scalar()
        if valid is False:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {_NAME}")
        op.execute(
            f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {_NAME} ON chat_sessions "
            "(((metadata -> 'fork') ->> 'source_chat_id')) "
            "WHERE ((metadata -> 'fork') ->> 'source_chat_id') IS NOT NULL"
        )


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    with unhurried(op):
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {_NAME}")
