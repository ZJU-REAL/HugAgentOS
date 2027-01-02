"""Store every model_steps record in its canonical shape (CE chain of ``stepscanon01``).

Revision ID: ce_0057
Revises: ce_0056
"""

from alembic import op

revision = "ce_0057"
down_revision = "ce_0056"
branch_labels = None
depends_on = None


def upgrade() -> None:
    from core.foundation.db.upgrades.model_steps_upgrade import canonicalize_stored_model_steps

    canonicalize_stored_model_steps(op.get_bind())


def downgrade() -> None:
    # The canonical record is a valid record for the previous code too.
    pass
