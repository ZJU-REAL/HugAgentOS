"""Store each model's thinking levels from low to high.

Revision ID: ce_effortorder01
Revises: ce_dbfixindex01
Create Date: 2026-12-31
"""

from alembic import op
from core.foundation.db.upgrades.data_repair import order_reasoning_levels

revision = "ce_effortorder01"
down_revision = "ce_dbfixindex01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    order_reasoning_levels(op.get_bind())


def downgrade() -> None:
    # The ordered list is just as valid for the previous code.
    pass
