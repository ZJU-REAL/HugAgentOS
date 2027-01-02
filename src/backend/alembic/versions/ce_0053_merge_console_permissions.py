"""Merge the content-management console permission into system configuration.

The console used to be split into a content-management side (``can_content_manage``)
and a system-configuration side (``can_system_config``). It is now one permission.
Every personal layer that granted ``can_content_manage`` now grants
``can_system_config``, and ``can_content_manage`` is removed.

Revision ID: ce_0053
Revises: ce_0052
"""

from alembic import op

revision = "ce_0053"
down_revision = "ce_0052"
branch_labels = None
depends_on = None


def upgrade():
    from core.foundation.db.upgrades.data_repair import merge_permission_bit

    merge_permission_bit(op.get_bind(), "can_content_manage", "can_system_config")


def downgrade():
    # Which grants came from can_content_manage is not recorded; they cannot be split again.
    pass
