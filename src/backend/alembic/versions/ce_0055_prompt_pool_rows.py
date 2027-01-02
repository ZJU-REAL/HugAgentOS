"""Store prompt versions as rows instead of one shared JSON document.

The whole pool used to live in ``content_blocks`` row ``prompt_versions`` and every save
rewrote all of it, so two administrators saving at once silently overwrote each other.
Versions, activations and custom kinds now get their own tables; each version row has a
``revision`` used for optimistic locking.

Revision ID: ce_0055
Revises: ce_0054
"""

import sqlalchemy as sa
from alembic import op

revision = "ce_0055"
down_revision = "ce_0054"
branch_labels = None
depends_on = None


def upgrade() -> None:
    from core.foundation.db.upgrades.prompt_pool_upgrade import (
        create_prompt_pool_tables,
        move_prompt_pool_to_rows,
    )

    bind = op.get_bind()
    create_prompt_pool_tables(bind)
    move_prompt_pool_to_rows(bind)


def downgrade() -> None:
    from core.foundation.db.upgrades.prompt_pool_upgrade import move_prompt_pool_to_document

    bind = op.get_bind()
    move_prompt_pool_to_document(bind)
    for table in ("prompt_pool_active", "prompt_pool_versions", "prompt_pool_kinds"):
        if sa.inspect(bind).has_table(table):
            op.drop_table(table)
