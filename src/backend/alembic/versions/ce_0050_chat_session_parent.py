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


def _parent_keys() -> list[str]:
    """The names of the foreign key on ``parent_chat_id`` (a model-built one is named by the server)."""
    return [
        key["name"]
        for key in sa.inspect(op.get_bind()).get_foreign_keys("chat_sessions")
        if key["constrained_columns"] == ["parent_chat_id"]
    ]


def upgrade() -> None:
    # A model-built database has all of it; one reconciled by an earlier revision has the column
    # and the index but not the foreign key.
    present = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("chat_sessions")}
    keys = _parent_keys() if "parent_chat_id" in present else []
    if not keys:
        with op.batch_alter_table("chat_sessions") as batch_op:
            if "parent_chat_id" not in present:
                batch_op.add_column(sa.Column("parent_chat_id", sa.String(length=64), nullable=True))
            batch_op.create_foreign_key(
                "fk_chat_sessions_parent_chat_id",
                "chat_sessions",
                ["parent_chat_id"],
                ["chat_id"],
                ondelete="CASCADE",
            )
    op.create_index(
        "idx_chat_sessions_parent_chat_id", "chat_sessions", ["parent_chat_id"], if_not_exists=True
    )


def downgrade() -> None:
    op.drop_index("idx_chat_sessions_parent_chat_id", table_name="chat_sessions")
    with op.batch_alter_table("chat_sessions") as batch_op:
        for name in _parent_keys():
            if name:
                batch_op.drop_constraint(name, type_="foreignkey")
        batch_op.drop_column("parent_chat_id")
