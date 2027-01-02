"""Reconcile canonical model-step history for existing CE installations."""
from alembic import op

revision = "ce_0012"
down_revision = "ce_0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    from core.foundation.db.edition import ce_reconcile_schema_midway

    ce_reconcile_schema_midway(op.get_bind())


def downgrade() -> None:
    raise NotImplementedError("Model-step reconciliation preserves conversation history")
