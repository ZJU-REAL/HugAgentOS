"""Split the memory permission out of the evolution-console permission.

Long-term memory used to sit inside the evolution console, gated by
``can_use_evolution``. It now has its own settings page and capability bit
``can_use_memory`` (system default on). This copies every existing personal, team and
role ``can_use_evolution`` setting to ``can_use_memory`` so who has memory stays the same
after the upgrade; administrators can then change the two separately.

Revision ID: ce_0051
Revises: ce_0050
"""

from alembic import op

revision = "ce_0051"
down_revision = "ce_0050"
branch_labels = None
depends_on = None


def upgrade():
    from core.foundation.db.upgrades.data_repair import copy_permission_bit

    copy_permission_bit(op.get_bind(), "can_use_evolution", "can_use_memory")


def downgrade():
    # Older code ignores can_use_memory; leaving the copied bits in place is harmless.
    pass
