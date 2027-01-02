"""Index the KB indexing queue, allow one pending MCP application per server, drop unused wiki indexes.

Revision ID: ce_fixknowledge01
Revises: ce_evofix01
Create Date: 2026-12-26

``kb_wiki_pages`` carried four GIN indexes no query can use (search is a LIKE over several columns,
sources are matched in Python), and every page write maintained them, the full text included.
"""

import sqlalchemy as sa
from alembic import op
from core.foundation.db.upgrades.concurrent_indexes import unhurried

revision = "ce_fixknowledge01"
down_revision = "ce_evofix01"
branch_labels = None
depends_on = None

_CREATED = (
    (
        "idx_kb_documents_index_queue",
        "INDEX",
        "kb_documents (uploaded_at) WHERE indexing_status = 'processing' AND deleted_at IS NULL",
    ),
    (
        "uq_mcp_market_submissions_pending",
        "UNIQUE INDEX",
        "mcp_market_submissions (source_server_id, owner_user_id) WHERE status = 'pending' AND deleted_at IS NULL",
    ),
)
_DROPPED = (
    "idx_kb_wiki_pages_title_trgm",
    "idx_kb_wiki_pages_fulltext",
    "idx_kb_wiki_pages_chunk_refs",
    "idx_kb_wiki_pages_source_refs",
)


def _create(statements) -> None:
    """Create each index that is missing; one left invalid by an interrupted build is built again."""
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        for name, kind, target in statements:
            op.execute(f"CREATE {kind} IF NOT EXISTS {name} ON {target}")
        return
    with unhurried(op):
        for name, kind, target in statements:
            broken = op.get_bind().execute(
                sa.text("SELECT 1 FROM pg_index WHERE indexrelid = to_regclass(:name) AND NOT indisvalid"),
                {"name": name},
            ).first()
            if broken:
                op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
            op.execute(f"CREATE {kind} CONCURRENTLY IF NOT EXISTS {name} ON {target}")


def _drop(names) -> None:
    if op.get_bind().dialect.name != "postgresql":
        for name in names:
            op.execute(f"DROP INDEX IF EXISTS {name}")
        return
    with unhurried(op):
        for name in names:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")


def upgrade() -> None:
    # A double click could leave two applications for one server; the newest is the one to review.
    op.execute(
        "UPDATE mcp_market_submissions SET status = 'withdrawn', deleted_at = CURRENT_TIMESTAMP "
        "WHERE status = 'pending' AND deleted_at IS NULL AND EXISTS ("
        "SELECT 1 FROM mcp_market_submissions AS newer "
        "WHERE newer.status = 'pending' AND newer.deleted_at IS NULL "
        "AND newer.source_server_id = mcp_market_submissions.source_server_id "
        "AND newer.owner_user_id = mcp_market_submissions.owner_user_id "
        "AND (newer.created_at, newer.submission_id) "
        "> (mcp_market_submissions.created_at, mcp_market_submissions.submission_id))"
    )
    _create(_CREATED)
    _drop(_DROPPED)


def downgrade() -> None:
    # The wiki indexes are not restored: this chain's baseline builds the tables from the models,
    # which never declared them.
    _drop([name for name, *_ in _CREATED])
