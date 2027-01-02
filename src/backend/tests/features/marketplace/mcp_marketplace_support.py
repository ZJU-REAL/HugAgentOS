"""Shared database, market rows and probe stubs for the MCP marketplace tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy.orm import sessionmaker

from core.capabilities.mcp.oauth import install_flow as oauth
from core.capabilities.mcp.tool_metadata import tool_snapshot_hash
from core.capabilities.mcp.connection import encrypt_mcp_headers
from core.foundation.db.engine import Base
from core.foundation.db.models import AdminMcpServer
from features.marketplace import (
    mcp_administration,
    mcp_installation,
    mcp_publishing,
    mcp_revalidation,
    mcp_submissions,
    mcp_versions,
)
from features.marketplace.models import McpMarketItem, McpMarketVersion
from tests.db_support import memory_engine, share_factory

_IS_CE_TREE = not (Path(__file__).resolve().parents[3] / "edition_ee").exists()
_PROBE_MODULES = (mcp_installation, mcp_revalidation, mcp_submissions, mcp_publishing)
_CACHE_MODULES = (mcp_installation, mcp_administration, mcp_versions, mcp_publishing)


@pytest.fixture
def db(monkeypatch):
    # One connection for every thread: marketplace steps run in worker threads.
    engine = memory_engine()
    Session = sessionmaker(bind=engine, autoflush=False, future=True)
    session = Session()
    share_factory(monkeypatch, Session)
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(engine)


def _tools(*names: str):
    return [
        {
            "name": name,
            "description": f"Tool {name}",
            "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}},
        }
        for name in names
    ]


def _private_server(db, *, owner: str | None = "u1", server_id: str = "umcp_source", url: str = "https://mcp.example.test/mcp"):
    row = AdminMcpServer(
        server_id=server_id,
        display_name="Acme Search",
        description="Search Acme documents",
        transport="streamable_http",
        url=url,
        headers=encrypt_mcp_headers({"Authorization": "Bearer publisher-secret"}),
        tools_json=_tools("search_documents"),
        is_enabled=True,
        owner_user_id=owner,
    )
    db.add(row)
    db.commit()
    return row


def _approved_market(db, *, source="community", url="https://mcp.example.test/mcp", auth_schema=None):
    snapshot = _tools("search_documents")
    item = McpMarketItem(
        slug="acme-search",
        display_name="Acme Search",
        description="Search Acme documents",
        category="信息检索",
        tags=["search"],
        publisher_name="Acme",
        source=source,
        latest_version_id="mcpver_1",
        status="active",
    )
    version = McpMarketVersion(
        version_id="mcpver_1",
        slug="acme-search",
        version="1.0.0",
        transport="streamable_http",
        url=url,
        auth_schema=auth_schema or [
            {"key": "Authorization", "label": "Authorization", "target": "header", "required": True, "secret": True}
        ],
        tools_json=snapshot,
        tool_hash=tool_snapshot_hash(snapshot),
        source_server_id="umcp_source",
    )
    db.add_all([item, version])
    db.commit()
    return item, version


def _patch_probe(monkeypatch, tools=None, *, skip_validate: bool = False):
    async def _validate(*args, **kwargs):
        return None

    async def _probe(row, **_options):
        if tools is not None:
            row.tools_json = tools
        return True, ""

    for mod in _PROBE_MODULES:
        if not skip_validate:
            monkeypatch.setattr(mod, "validate_remote_mcp_url", _validate)
        monkeypatch.setattr(mod, "probe_mcp_connectivity", _probe)
    for mod in _CACHE_MODULES:
        monkeypatch.setattr(mod, "refresh_mcp_caches", lambda: None)


async def submit_server(source):
    return await mcp_submissions.submit_to_marketplace(
        source.server_id, owner_user_id="u1", submitter_name="Alice", category="信息检索", version="1.0.0"
    )


def oauth_flow(**fields):
    """An OAuth install flow of ``u1``, waiting to run."""
    return oauth.OAuthInstallFlow(**{
        "flow_id": "flow-under-test", "slug": "", "owner_user_id": "u1", "installed_by": "u1",
        "auth_method": "oauth2", "credentials": {},
        "callback_url": "https://agent.example.test/api/v1/mcp-market/oauth/callback", **fields,
    })


async def _install_market(slug: str, owner: str | None = "u2", credentials: dict | None = None, *, installed_by: str | None = None):
    return await mcp_installation.install_market_item(
        slug,
        owner_user_id=owner,
        installed_by=installed_by or (owner or "admin"),
        credentials={} if credentials is None else credentials,
    )


class MemoryState:
    def __init__(self):
        self.values = {}

    async def get(self, key):
        return self.values.get(key)

    async def put(self, key, value, **kwargs):
        self.values[key] = value
