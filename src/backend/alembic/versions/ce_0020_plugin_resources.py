"""Register plugin resource tables for existing community installations."""
from alembic import op

revision = "ce_0020"
down_revision = "ce_0019"
branch_labels = None
depends_on = None


def upgrade():
    from core.foundation.db.edition import ce_reconcile_schema_midway
    from core.foundation.db.upgrades.chat_sequence_upgrade import upgrade_chat_sequences, upgrade_run_constraints

    ce_reconcile_schema_midway(op.get_bind())
    upgrade_chat_sequences(op)
    upgrade_run_constraints(op)


def downgrade():
    for table in ("plugin_resource_asset_tickets", "plugin_resource_tickets", "plugin_resource_checkpoints", "plugin_resources", "plugin_resource_packages"):
        op.drop_table(table)
