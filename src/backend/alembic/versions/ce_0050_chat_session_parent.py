"""Side chats: ``chat_sessions.parent_chat_id`` links a hidden side chat to its parent chat.

Additive only: nullable, indexed, cascading with the parent row. Anchor details stay in the
side chat's ``metadata.side_of``.

Revision ID: ce_0050
Revises: ce_0049
"""

import sqlalchemy as sa
from alembic import op

revision = "ce_0050"
down_revision = "ce_0049"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # CE's initial create_all may already contain the current columns and indexes.
    present = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("chat_sessions")}
    if "parent_chat_id" in present:
        return
    with op.batch_alter_table("chat_sessions") as batch_op:
        batch_op.add_column(sa.Column("parent_chat_id", sa.String(length=64), nullable=True))
        batch_op.create_foreign_key(
            "fk_chat_sessions_parent_chat_id",
            "chat_sessions",
            ["parent_chat_id"],
            ["chat_id"],
            ondelete="CASCADE",
        )
    op.create_index("idx_chat_sessions_parent_chat_id", "chat_sessions", ["parent_chat_id"])


def downgrade() -> None:
    op.drop_index("idx_chat_sessions_parent_chat_id", table_name="chat_sessions")
    with op.batch_alter_table("chat_sessions") as batch_op:
        batch_op.drop_constraint("fk_chat_sessions_parent_chat_id", type_="foreignkey")
        batch_op.drop_column("parent_chat_id")
