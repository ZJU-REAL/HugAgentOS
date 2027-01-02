"""Drop JSON GIN indexes no query uses and single-column indexes a wider index already serves.

Revision ID: ce_0058
Revises: ce_0057
Create Date: 2026-12-24
"""

from alembic import op
from core.foundation.db.upgrades.retired_indexes import (
    drop_retired_indexes,
    restore_retired_indexes,
)

revision = "ce_0058"
down_revision = "ce_0057"
branch_labels = None
depends_on = None


def upgrade() -> None:
    drop_retired_indexes(op.get_bind())


def downgrade() -> None:
    restore_retired_indexes(op.get_bind(), model_schema=True)
