"""Remove the retired chart MCP and its live configuration in one transaction.

Used by both Alembic and create_all/local startup. Existing artifacts, execution
history, prompt text and model providers are intentionally outside this operation.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import sqlalchemy as sa
from core.foundation.db.constants import MODEL_CONFIG_REVISION_KEY
from core.foundation.db.upgrades._sqlite_ddl import autoload_table_getter
from core.foundation.db.upgrades.rebind_mcp_ids import rebind_mcp_ids, rebind_value

CHART_SERVER_ID = "generate_chart_tool"


# Catalog documents that list MCP servers by id.
_CATALOG_BLOCKS = ("catalog", "catalog_overrides", "tool_names", "mcp_tool_names")


def _chart_identities(bind: sa.Connection, table) -> tuple[set[str], set[str]]:
    """``(server ids, market slugs)`` under which the chart server was published or installed."""
    server_ids, slugs = {CHART_SERVER_ID}, set()
    versions, installs = table("mcp_market_versions"), table("mcp_market_installations")
    if versions is not None:
        own = versions.c.source_server_id == CHART_SERVER_ID
        slugs.update(bind.execute(sa.select(versions.c.slug).where(own)).scalars())
    if installs is not None:
        own = installs.c.server_id == CHART_SERVER_ID
        slugs.update(bind.execute(sa.select(installs.c.slug).where(own)).scalars())
        installed = sa.select(installs.c.server_id).where(installs.c.slug.in_(slugs))
        server_ids.update(bind.execute(installed).scalars())
    return server_ids, slugs


def _chart_rows(server_ids: set[str], slugs: set[str]):
    """``(table, condition on its columns)`` of what belongs to the chart server."""
    yield "mcp_market_installations", lambda c: sa.or_(
        c.slug.in_(slugs), c.server_id.in_(server_ids)
    )
    yield "marketplace_listing_states", lambda c: sa.and_(
        c.kind == "mcp", c.item_id.in_(slugs | server_ids)
    )
    yield "mcp_market_submissions", lambda c: c.source_server_id.in_(server_ids)
    yield "mcp_market_versions", lambda c: c.slug.in_(slugs)
    yield "mcp_market_items", lambda c: c.slug.in_(slugs)
    yield "admin_mcp_servers", lambda c: c.server_id.in_(server_ids)
    yield "model_role_assignments", lambda c: c.role_key == "chart"
    yield "catalog_overrides", lambda c: sa.and_(c.kind == "mcp", c.item_id.in_(server_ids))


def _clean_catalog_blocks(bind: sa.Connection, blocks: sa.Table, mapping: dict) -> int:
    changed = 0
    rows = bind.execute(
        sa.select(blocks.c.id, blocks.c.payload).where(blocks.c.id.in_(_CATALOG_BLOCKS))
    ).mappings()
    for row in rows:
        cleaned = rebind_value(row["payload"], mapping)
        if cleaned != row["payload"]:
            bind.execute(blocks.update().where(blocks.c.id == row["id"]).values(payload=cleaned))
            changed += 1
    return changed


def _announce_model_change(bind: sa.Connection, blocks: sa.Table) -> None:
    """Existing workers observe committed model changes on their next lookup.

    Written here and not through ``config_revision``: an old table may lack its columns.
    """
    values = {"payload": {"revision": uuid.uuid4().hex}}
    if "updated_at" in blocks.c:
        values["updated_at"] = datetime.now(timezone.utc)
    if "updated_by" in blocks.c:
        values["updated_by"] = "chart_retirement"
    own = blocks.c.id == MODEL_CONFIG_REVISION_KEY
    if bind.execute(sa.select(blocks.c.id).where(own)).first():
        bind.execute(blocks.update().where(own).values(**values))
    else:
        bind.execute(blocks.insert().values(id=MODEL_CONFIG_REVISION_KEY, **values))


def retire_chart_mcp(bind: sa.Connection, *, skill_ids: set[str] | None = None) -> dict[str, int]:
    """Delete only chart configuration; the caller owns commit/rollback.

    ``skill_ids`` collects the skills whose bindings were rewritten (see ``rebind_mcp_ids``).
    """
    _names, table = autoload_table_getter(bind)
    server_ids, slugs = _chart_identities(bind, table)
    counts = {}
    for name, condition in _chart_rows(server_ids, slugs):
        target = table(name)
        if target is not None:
            deleted = bind.execute(target.delete().where(condition(target.c))).rowcount
            if deleted:
                counts[name] = deleted

    # Agents, modes, tasks and skills that named the chart server simply lose it.
    unbound = {server_id: [] for server_id in server_ids}
    counts.update(rebind_mcp_ids(bind, unbound, skill_ids=skill_ids))
    blocks = table("content_blocks")
    if blocks is not None:
        cleaned = _clean_catalog_blocks(bind, blocks, unbound)
        if cleaned:
            counts["content_blocks"] = cleaned
        if counts.get("model_role_assignments"):
            _announce_model_change(bind, blocks)
    return counts
