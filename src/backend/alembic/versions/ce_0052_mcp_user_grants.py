"""Store each user's OAuth sign-in to plugin-provided MCP servers.

Revision ID: ce_0052
Revises: ce_0051
"""

import sqlalchemy as sa
from alembic import op

revision = "ce_0052"
down_revision = "ce_0051"
branch_labels = None
depends_on = None


def upgrade():
    # CE's initial create_all may already contain the current model tables.
    if "mcp_user_grants" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "mcp_user_grants",
        sa.Column(
            "server_id",
            sa.String(100),
            sa.ForeignKey("admin_mcp_servers.server_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "user_id",
            sa.String(64),
            sa.ForeignKey("users_shadow.user_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("bundle", sa.Text(), nullable=False),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), nullable=False),
    )


def downgrade():
    op.drop_table("mcp_user_grants")
