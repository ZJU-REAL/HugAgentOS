"""Compress the large conversation JSON columns with lz4 (PostgreSQL 14+; no row is rewritten).

Revision ID: ce_0059
Revises: ce_0058
Create Date: 2026-12-24
"""

from alembic import op
from core.foundation.db.upgrades.toast_compression import use_lz4, use_server_default

revision = "ce_0059"
down_revision = "ce_0058"
branch_labels = None
depends_on = None


def upgrade() -> None:
    use_lz4(op.get_bind())


def downgrade() -> None:
    use_server_default(op.get_bind())
