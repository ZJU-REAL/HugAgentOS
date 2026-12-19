"""End-to-end service tests for the reviewed MCP marketplace lifecycle."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import importlib.util
import json
from pathlib import Path
import socket
from types import SimpleNamespace

import httpx
import pytest
from mcp.shared.auth import OAuthToken

from api.routes.v1 import admin_mcp_servers as admin_mcp_routes, me_capabilities as me_capability_routes
from core.capabilities.mcp import management, oauth as oauth_service
from core.capabilities.mcp.management import (
    decrypt_mcp_headers,
    encrypt_legacy_mcp_headers,
    encrypt_mcp_headers,
    mask_mcp_headers,
    materialize_mcp_http_connection,
    mcp_oauth_bundle_storage_key,
    mcp_query_secret_storage_key,
    tool_snapshot_hash,
    validate_remote_mcp_url,
)
from core.capabilities.mcp.oauth_storage import OAuthBundleStorage
from core.capabilities.mcp.service import McpServerConfigService
from core.db.engine import Base
from core.db.models import AdminMcpServer
from core.infra.exceptions import BadRequestError, ResourceNotFoundError
from core.llm.mcp.client import make_client
from features.marketplace import (
    edition as listing,
    mcp_administration,
    mcp_curated,
    mcp_installation,
    mcp_listing,
    mcp_publishing,
    mcp_revalidation,
    mcp_submissions,
    mcp_versions,
)
from features.marketplace.models import (
    McpMarketInstallation,
    McpMarketItem,
    McpMarketSubmission,
    McpMarketVersion,
)
from sqlalchemy.orm import sessionmaker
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


def _approved_market(db, *, tools=None):
    snapshot = tools or _tools("search_documents")
    item = McpMarketItem(
        slug="acme-search",
        display_name="Acme Search",
        description="Search Acme documents",
        category="信息检索",
        tags=["search"],
        publisher_name="Acme",
        source="community",
        latest_version_id="mcpver_1",
        status="active",
    )
    version = McpMarketVersion(
        version_id="mcpver_1",
        slug="acme-search",
        version="1.0.0",
        transport="streamable_http",
        url="https://mcp.example.test/mcp",
        auth_schema=[
            {"key": "Authorization", "label": "Authorization", "target": "header", "required": True, "secret": True}
        ],
        tools_json=snapshot,
        tool_hash=tool_snapshot_hash(snapshot),
        source_server_id="umcp_source",
    )
    db.add_all([item, version])
    db.commit()
    return item, version


def _patch_cache_refresh(monkeypatch, *, include_admin_routes: bool = False):
    for mod in _CACHE_MODULES:
        monkeypatch.setattr(mod, "refresh_mcp_caches", lambda: None)
    if include_admin_routes:
        monkeypatch.setattr(admin_mcp_routes, "_refresh_caches", lambda: None)


def _patch_probe(monkeypatch, tools=None, *, probe_fn=None, skip_validate: bool = False, include_admin_routes: bool = False):
    async def _validate(*args, **kwargs):
        return None

    async def _default_probe(row, **_options):
        if tools is not None:
            row.tools_json = tools
        return True, ""

    probe = probe_fn or _default_probe
    for mod in _PROBE_MODULES:
        if not skip_validate:
            monkeypatch.setattr(mod, "validate_remote_mcp_url", _validate)
        monkeypatch.setattr(mod, "probe_mcp_connectivity", probe)
    if include_admin_routes:
        monkeypatch.setattr(admin_mcp_routes, "_probe_connectivity", probe)
    _patch_cache_refresh(monkeypatch, include_admin_routes=include_admin_routes)


def _admin_private_market(db, *, auth_schema=None, url: str = "http://mcp:9102/mcp/"):
    """An admin-published item whose endpoint lives on the deployment's own network."""
    snapshot = _tools("search_documents")
    item = McpMarketItem(
        slug="builtin-search",
        display_name="联网搜索",
        description="Built-in search MCP",
        category="信息检索",
        tags=["search"],
        publisher_name="平台",
        source="admin",
        latest_version_id="mcpver_builtin",
        status="active",
    )
    version = McpMarketVersion(
        version_id="mcpver_builtin",
        slug="builtin-search",
        version="1.0.0",
        transport="streamable_http",
        url=url,
        auth_schema=auth_schema or [],
        tools_json=snapshot,
        tool_hash=tool_snapshot_hash(snapshot),
    )
    db.add_all([item, version])
    db.commit()
    return item, version


def _patch_install_side_effects(monkeypatch, *, resolves_to: str = "172.27.0.4"):
    """Keep the real URL guard in play while stubbing the network around it."""
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (resolves_to, 9102))],
    )
    _patch_probe(monkeypatch, skip_validate=True)


async def _publish_admin_source(
    db,
    monkeypatch,
    server_id: str,
    *,
    url: str = "https://mcp.example.test/mcp",
    link_as_installation: bool = False,
):
    source = _private_server(db, owner=None, server_id=server_id, url=url)
    _patch_probe(monkeypatch)
    published = await mcp_publishing.publish_admin_server(
        source.server_id,
        mcp_publishing.Publication(
            category="信息检索",
            version="1.0.0",
            link_as_installation=link_as_installation,
        ),
    )
    return source, published


async def _install_market(slug: str, owner: str | None = "u2", credentials: dict | None = None, *, installed_by: str | None = None):
    return await mcp_installation.install_market_item(
        slug,
        owner_user_id=owner,
        installed_by=installed_by or (owner or "admin"),
        credentials={} if credentials is None else credentials,
    )


@asynccontextmanager
async def _fake_redis_env(monkeypatch):
    import fakeredis.aioredis

    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr("core.infra.ephemeral.get_redis", lambda **_: fake_redis)
    monkeypatch.setattr("core.infra.ephemeral.redis_configured", lambda: True)
    try:
        yield fake_redis
    finally:
        oauth_service.process_state().flows.clear()
        await fake_redis.aclose()


class MemoryState:
    def __init__(self):
        self.values = {}

    async def get(self, key):
        return self.values.get(key)

    async def put(self, key, value, **kwargs):
        self.values[key] = value
