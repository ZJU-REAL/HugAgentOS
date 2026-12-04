"""Plugin connectors behind OAuth: every user signs in with their own account."""
from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest
from core.capabilities.mcp import oauth, plugin_oauth, user_grants
from core.capabilities.mcp.service import McpServerConfigService
from core.capabilities.plugins.management import lifecycle
from core.db.models import AdminMcpServer, InstalledPlugin, McpUserGrant
from core.infra.exceptions import ResourceNotFoundError
from tests.db_support import memory_engine, patch_session_local, session_factory

URL = "https://mcp.example.test/mcp"
TOKENS = {"access_token": "t", "token_type": "Bearer"}


class MemoryState:
    def __init__(self):
        self.values = {}

    async def get(self, key):
        return self.values.get(key)

    async def put(self, key, value, **kwargs):
        self.values[key] = value


@pytest.fixture
def db(monkeypatch):
    engine = memory_engine()
    factory = patch_session_local(
        monkeypatch,
        session_factory(engine),
        "core.capabilities.mcp.service",
        user_grants,
    )
    try:
        with factory() as session:
            yield session
    finally:
        engine.dispose()


def _install(db, *, owner=None, enabled=True):
    db.add(AdminMcpServer(
        server_id="acme_mcp", display_name="Acme", description="", transport="streamable_http",
        url=URL, headers={}, is_enabled=enabled, owner_user_id=owner, source_plugin="acme",
    ))
    db.add(InstalledPlugin(
        install_id="p1", slug="acme", name="Acme", version="1.0.0", owner_user_id=owner,
        source="imported_claude", component_ids={"skills": [], "mcp": ["acme_mcp"]},
    ))
    db.commit()


async def _sign_in(monkeypatch, user, *, tokens=TOKENS):
    monkeypatch.setattr(oauth, "get_ephemeral_state", lambda: MemoryState())
    monkeypatch.setattr(oauth, "validate_remote_mcp_url", AsyncMock())

    async def probe(row, *, validate, oauth_provider, timeout_seconds):
        storage = oauth_provider.context.storage
        if tokens:
            storage.bundle["tokens"] = {**tokens, "access_token": f"token-{user}"}
        row.tools_json = [{"name": "search", "inputSchema": {"type": "object"}}]
        return True, ""

    monkeypatch.setattr(oauth, "probe_mcp_connectivity", probe)
    flow = oauth.OAuthInstallFlow(
        flow_id=f"flow-{user}", slug="", owner_user_id=user, installed_by=user,
        auth_method="oauth2", credentials={},
        callback_url="https://agent.example.test/api/v1/mcp-market/oauth/callback",
        grant_target=plugin_oauth.PluginGrantTarget("p1", "acme_mcp", user),
    )
    await oauth.run_flow(flow)
    return flow


async def _token(user):
    cfg = McpServerConfigService().get_owned_servers(user).get("acme_mcp") or {}
    provider = cfg.get("oauth_provider")
    return (await provider.context.storage.get_tokens()).access_token if provider else None


@pytest.mark.asyncio
async def test_global_plugin_keeps_accounts_apart(db, monkeypatch):
    _install(db)
    for user in ("u1", "u2"):
        flow = await _sign_in(monkeypatch, user)
        assert flow.status == "completed", flow.error
    assert await _token("u1") == "token-u1"
    assert await _token("u2") == "token-u2"
    assert await _token("u3") is None
    shared = McpServerConfigService().get_all_servers(use_cache=False)["acme_mcp"]
    assert "oauth_provider" not in shared
    assert "token-u1" not in db.query(McpUserGrant).filter_by(user_id="u1").one().bundle

    plugin_oauth.revoke(db, "p1", "acme_mcp", "u1")
    assert await _token("u1") is None
    assert await _token("u2") == "token-u2"


@pytest.mark.asyncio
async def test_private_plugin_is_signed_in_only_by_its_owner(db, monkeypatch):
    _install(db, owner="u1")
    assert (await _sign_in(monkeypatch, "u2")).status == "failed"
    assert (await _sign_in(monkeypatch, "u1")).status == "completed"
    assert await _token("u1") == "token-u1"
    with pytest.raises(ResourceNotFoundError):
        await plugin_oauth.authorization_status("p1", "u2")


@pytest.mark.asyncio
async def test_token_is_not_sent_to_a_changed_address_or_disabled_connector(db, monkeypatch):
    _install(db)
    await _sign_in(monkeypatch, "u1")
    assert await _token("u1") == "token-u1"
    row = db.query(AdminMcpServer).filter_by(server_id="acme_mcp").one()
    row.url = "https://elsewhere.example.test/mcp"
    db.commit()
    assert await _token("u1") is None
    row.url, row.is_enabled = URL, False
    db.commit()
    assert "acme_mcp" not in McpServerConfigService().get_owned_servers("u1", enabled_only=False)


@pytest.mark.asyncio
async def test_server_without_login_reports_it_and_stores_nothing(db, monkeypatch):
    _install(db)
    flow = await _sign_in(monkeypatch, "u1", tokens=None)
    assert flow.status == "failed" and "没有要求登录" in flow.error
    assert db.query(McpUserGrant).count() == 0


@pytest.mark.asyncio
async def test_refresh_updates_the_grant_but_never_restores_a_revoked_one(db, monkeypatch):
    _install(db)
    await _sign_in(monkeypatch, "u1")
    cfg = McpServerConfigService().get_owned_servers("u1")["acme_mcp"]
    storage = cfg["oauth_provider"].context.storage
    tokens = await storage.get_tokens()
    await storage.set_tokens(tokens.model_copy(update={"access_token": "refreshed"}))
    assert await _token("u1") == "refreshed"
    plugin_oauth.revoke(db, "p1", "acme_mcp", "u1")
    await storage.set_tokens(tokens)
    assert await _token("u1") is None


@pytest.mark.asyncio
async def test_status_lists_only_connectors_that_ask_for_login(db, monkeypatch):
    _install(db)
    asks = AsyncMock(return_value=False)
    monkeypatch.setattr(plugin_oauth, "_asks_for_login", asks)
    assert await plugin_oauth.authorization_status("p1", "u1") == []
    asks.return_value = True
    assert (await plugin_oauth.authorization_status("p1", "u1"))[0]["authorized"] is False
    # No answer is not "no login needed": the user must still find the sign-in.
    asks.return_value = None
    assert (await plugin_oauth.authorization_status("p1", "u1"))[0]["reachable"] is False
    user_grants.save(db, server_id="acme_mcp", user_id="u1", bundle=json.loads('{"tokens": {}}'))
    db.commit()
    asks.return_value = False
    assert (await plugin_oauth.authorization_status("p1", "u1"))[0]["authorized"] is True


def test_uninstall_forgets_sign_ins(db):
    _install(db)
    user_grants.save(db, server_id="acme_mcp", user_id="u1", bundle={})
    db.commit()
    lifecycle.uninstall_plugin(db, "p1", owner_user_id=None)
    assert db.query(McpUserGrant).count() == 0
