"""Bring the built-in MCP rows of a database in line with this build, at startup."""

from __future__ import annotations

from typing import List

from core.capabilities.mcp.builtin_specs import BUILTIN_MCP_SERVERS, removed_builtin_ids
from core.capabilities.mcp.configured_servers import McpServerConfigService
from core.capabilities.skills.store import write as skill_store
from core.foundation.config.mcp_config import mcp_http_url
from core.foundation.db.models import AdminMcpServer
from core.foundation.db.upgrades.retire_chart_mcp import retire_chart_mcp
from extensions.mcp_servers._ports import PORTS


def prune_removed_builtin_mcp_servers(db) -> List[str]:
    rebound_skills: set[str] = set()
    if retire_chart_mcp(db.connection(), skill_ids=rebound_skills):
        skill_store.rewritten(db, rebound_skills)
        db.commit()
        McpServerConfigService.get_instance().invalidate_cache()

    rows = (
        db.query(AdminMcpServer)
        .filter(
            AdminMcpServer.server_id.in_(removed_builtin_ids()),
            AdminMcpServer.owner_user_id.is_(None),
            AdminMcpServer.source_plugin.is_(None),
        )
        .all()
    )
    pruned = sorted(row.server_id for row in rows)
    if not pruned:
        return []
    for row in rows:
        db.delete(row)
    db.commit()
    McpServerConfigService.get_instance().invalidate_cache()
    return pruned


def seed_builtin_mcp_servers_if_empty(db) -> List[str]:
    if (
        db.query(AdminMcpServer.server_id)
        .filter(
            AdminMcpServer.owner_user_id.is_(None),
            AdminMcpServer.source_plugin.is_(None),
        )
        .first()
        is not None
    ):
        return []
    seeded: List[str] = []
    for spec in BUILTIN_MCP_SERVERS:
        sid = spec["server_id"]
        if PORTS.get(sid) is None:
            continue
        db.add(
            AdminMcpServer(
                server_id=sid,
                display_name=spec["display_name"],
                description=spec.get("description", ""),
                user_intro=spec.get("user_intro"),
                transport="streamable_http",
                url=mcp_http_url(sid),
                is_enabled=spec.get("is_enabled", True),
                sort_order=spec.get("sort_order", 0),
                icon=spec.get("icon"),
            )
        )
        seeded.append(sid)
    if seeded:
        db.commit()
    return seeded
