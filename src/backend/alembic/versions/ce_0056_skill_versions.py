"""Skill version history, skill classification and per-run prompt versions.

``admin_skill_versions`` keeps one immutable snapshot per skill change so the correction
loop and administrators can inspect and roll back a skill version by version; every
existing skill gets its current content as the first version. ``admin_skills`` gains the
module/scene/department classification and the case-reference settings, and
``chat_runs.prompt_versions`` records which prompt versions a run used.

Revision ID: ce_0056
Revises: ce_0055
"""

from alembic import op

revision = "ce_0056"
down_revision = "ce_0055"
branch_labels = None
depends_on = None


def upgrade() -> None:
    from core.foundation.db.upgrades.skill_versions_upgrade import (
        seed_initial_skill_versions,
        upgrade_schema,
    )

    upgrade_schema(op)
    seed_initial_skill_versions(op.get_bind())


def downgrade() -> None:
    from core.foundation.db.upgrades.skill_versions_upgrade import downgrade_schema

    downgrade_schema(op)
