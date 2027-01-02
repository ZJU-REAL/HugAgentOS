"""Reconcile device-bound channel execution tables for existing CE installs."""
from alembic import op

revision = "ce_0010"
down_revision = "ce_0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    from core.foundation.db.edition import ce_reconcile_schema_midway
    ce_reconcile_schema_midway(op.get_bind())


def downgrade() -> None:
    raise NotImplementedError("Channel relay reconciliation preserves user data")
