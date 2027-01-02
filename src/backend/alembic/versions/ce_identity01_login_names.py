"""One login name per local account.

Revision ID: ce_identity01
Revises: ce_fixschema01
Create Date: 2026-12-26
"""

import logging

import sqlalchemy as sa
from alembic import op
from core.foundation.db.upgrades.concurrent_indexes import unhurried

revision = "ce_identity01"
down_revision = "ce_fixschema01"
branch_labels = None
depends_on = None

logger = logging.getLogger("alembic.runtime.migration")

_LOCAL = "user_center_id = user_id"  # a local account is its own user center; SSO names may repeat


def _rename_duplicate_logins(bind) -> None:
    """Local accounts created at the same moment could share a login name, and only one of them
    could sign in. The oldest keeps the name; the others get a free one and are logged."""
    rows = bind.execute(sa.text(
        f"SELECT user_id, username FROM users_shadow WHERE {_LOCAL} AND username IN ("
        f"SELECT username FROM users_shadow WHERE {_LOCAL} GROUP BY username HAVING count(*) > 1) "
        "ORDER BY username, created_at, user_id"
    )).all()
    kept = set()
    for user_id, username in rows:
        if username not in kept:
            kept.add(username)
            continue
        suffix, name = 1, username
        while bind.execute(sa.text("SELECT 1 FROM users_shadow WHERE username = :n LIMIT 1"), {"n": name}).first():
            suffix += 1
            name = f"{username}_{suffix}"
        bind.execute(sa.text("UPDATE users_shadow SET username = :n WHERE user_id = :u"), {"n": name, "u": user_id})
        logger.warning("Duplicate login name: account %s renamed from %s to %s", user_id, username, name)


def _drop_if_invalid(bind, name) -> None:
    """A concurrent build that failed leaves an unusable index, which IF NOT EXISTS would keep."""
    if bind.dialect.name == "postgresql" and bind.execute(sa.text(
        "SELECT 1 FROM pg_index WHERE indexrelid = to_regclass(:n) AND NOT indisvalid"), {"n": name}).first():
        op.drop_index(name, table_name="users_shadow", postgresql_concurrently=True)


def _create_login_indexes() -> None:
    _rename_duplicate_logins(op.get_bind())
    with unhurried(op):
        bind = op.get_bind()
        for name, unique, where in (
            ("idx_users_shadow_username", False, None),
            ("uq_users_shadow_local_username", True, sa.text(_LOCAL)),
        ):
            _drop_if_invalid(bind, name)
            op.create_index(
                name, "users_shadow", ["username"], unique=unique, if_not_exists=True,
                postgresql_concurrently=True, postgresql_where=where, sqlite_where=where,
            )


def _drop_login_indexes() -> None:
    with unhurried(op):
        for name in ("uq_users_shadow_local_username", "idx_users_shadow_username"):
            op.drop_index(name, table_name="users_shadow", if_exists=True, postgresql_concurrently=True)


def upgrade() -> None:
    _create_login_indexes()


def downgrade() -> None:
    _drop_login_indexes()
