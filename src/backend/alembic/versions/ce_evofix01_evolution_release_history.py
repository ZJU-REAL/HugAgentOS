"""Release step times, one release in flight per asset, and private backfilled episodes.

Revision ID: ce_evofix01
Revises: ce_fixfiles01
Create Date: 2026-12-26
"""

from alembic import op
from core.foundation.db.upgrades import release_history_upgrade

revision = "ce_evofix01"
down_revision = "ce_fixfiles01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    release_history_upgrade.upgrade(op)


def downgrade() -> None:
    release_history_upgrade.downgrade(op)
