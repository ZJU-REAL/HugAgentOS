"""Index what background loops and open pages poll for (PostgreSQL only).

Revision ID: ce_0060
Revises: ce_0059
Create Date: 2026-12-24
"""

from alembic import op
from core.foundation.db.upgrades.polling_indexes import create_polling_indexes, drop_polling_indexes

revision = "ce_0060"
down_revision = "ce_0059"
branch_labels = None
depends_on = None


def upgrade() -> None:
    create_polling_indexes(op.get_bind())


def downgrade() -> None:
    drop_polling_indexes(op.get_bind())
