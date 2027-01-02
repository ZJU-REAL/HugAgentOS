"""Schema audit: indexes and unique rules the community schema lacked, SQL NULL instead of JSON null.

* ``channel_inbound_receipts`` and two indexes for the desktop channel relay, as in ``fixschema01``.
* The log lookups by message and the unique rules on names, folders and mail addresses existed in
  the enterprise migrations only. A unique rule existing rows break is skipped with a warning (the
  start-up check tries it again): which row to rename is the owner's decision.
* JSON ``null`` in JSON columns becomes SQL NULL, in batches.

Revision ID: ce_fixschema01
Revises: ce_0060
Create Date: 2026-12-26
"""

import logging

import sqlalchemy as sa
from alembic import op

from core.foundation.db.upgrades.concurrent_indexes import create_indexes, drop_indexes
from core.foundation.db.upgrades.json_null_upgrade import clear_json_nulls

revision = "ce_fixschema01"
down_revision = "ce_0060"
branch_labels = None
depends_on = None

logger = logging.getLogger("alembic.runtime.migration")

_RECEIPTS = "channel_inbound_receipts"
_LOOKUPS = (
    ("ix_channel_relay_deadline", "channel_relay_deliveries", ["status", "deadline"], {}),
    ("ix_channel_relay_operation_prefix", "channel_relay_operations", ["operation_id"],
     {"postgresql_ops": {"operation_id": "varchar_pattern_ops"}}),
    ("idx_tool_call_logs_message_id", "tool_call_logs", ["message_id"], {}),
    ("idx_subagent_logs_message_id", "subagent_call_logs", ["message_id"], {}),
    ("idx_skill_call_logs_message_id", "skill_call_logs", ["message_id"], {}),
    ("idx_chat_runs_user_message_id", "chat_runs", ["user_message_id"], {}),
    ("idx_harness_usage_kind_created", "harness_usage_attempts", ["kind", "created_at"], {}),
    ("idx_chat_sessions_project", "chat_sessions", ["project_id"],
     {"postgresql_where": sa.text("project_id IS NOT NULL AND deleted_at IS NULL")}),
)
# (index, table, columns, rows it covers)
_UNIQUE = (
    ("uq_users_shadow_local_email", "users_shadow", ["email"], "user_center_id = user_id"),
    ("uq_chat_modes_official_slug", "chat_modes", ["slug"], "owner_user_id IS NULL AND deleted_at IS NULL"),
    ("ux_user_folders_name", "user_folders", ["user_id", "parent_folder_id", "name"], "deleted_at IS NULL"),
    ("ux_projects_personal_name", "projects", ["owner_user_id", "name"],
     "kind = 'personal' AND deleted_at IS NULL"),
    ("uq_projects_linked_user_folder_active", "projects", ["linked_folder_id"],
     "linked_folder_id IS NOT NULL AND deleted_at IS NULL"),
)


def _has_duplicates(name, table, columns, where) -> bool:
    keys = ", ".join(columns)
    complete = " AND ".join(f"{column} IS NOT NULL" for column in columns)  # NULLs never collide
    duplicate = op.get_bind().execute(sa.text(
        f"SELECT 1 FROM {table} WHERE {where} AND {complete} GROUP BY {keys} HAVING count(*) > 1 LIMIT 1"
    )).first()
    if duplicate:
        logger.warning("Index %s skipped: %s has rows with the same %s", name, table, keys)
    return duplicate is not None


def upgrade() -> None:
    if not sa.inspect(op.get_bind()).has_table(_RECEIPTS):
        op.create_table(
            _RECEIPTS,
            sa.Column("receipt_id", sa.String(64), primary_key=True),
            sa.Column("received_at", sa.TIMESTAMP(timezone=True), nullable=False),
        )
    op.create_index("ix_channel_inbound_receipts_received_at", _RECEIPTS, ["received_at"], if_not_exists=True)
    unique = [
        (name, table, columns, {"unique": True, "postgresql_where": sa.text(where)})
        for name, table, columns, where in _UNIQUE
        if not _has_duplicates(name, table, columns, where)
    ]
    create_indexes(op, [*_LOOKUPS, *unique])
    with op.get_context().autocommit_block():
        clear_json_nulls(op.get_bind())


def downgrade() -> None:
    drop_indexes(op, [(name, table) for name, table, *_ in (*_LOOKUPS, *_UNIQUE)])
    op.drop_table(_RECEIPTS)
