"""Repair chat summaries and tool previews; one evaluation per user and answer (CE chain of ``chatstate01``).

See ``core.foundation.db.upgrades.chat_state_repair``.

Revision ID: ce_chatstate01
Revises: ce_dbfixruns01
Create Date: 2026-12-26
"""

from alembic import op

revision = "ce_chatstate01"
down_revision = "ce_dbfixruns01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    from core.foundation.db.upgrades.chat_state_repair import repair_chat_state

    # Batches commit one by one, and an index can only be built concurrently outside a transaction.
    with op.get_context().autocommit_block():
        repair_chat_state(op.get_bind())


def downgrade() -> None:
    # The repaired rows are valid for the previous release too.
    op.execute("DROP INDEX IF EXISTS ux_message_feedback_message_user")
