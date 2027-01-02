"""MCP credentials at rest, the remote URL guard and the shared OAuth flow."""

from __future__ import annotations

import asyncio
import json
import socket
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import fakeredis.aioredis
import httpx2
import pytest
from api.routes.v1 import me_capabilities as me_capability_routes
from core.agent.mcp.client import make_client
from core.capabilities.mcp import network, probe
from core.capabilities.mcp.connection import (
    decrypt_mcp_headers,
    encrypt_legacy_mcp_headers,
    encrypt_mcp_headers,
    mask_mcp_headers,
    materialize_mcp_http_connection,
    mcp_oauth_bundle_storage_key,
    mcp_query_secret_storage_key,
)
from core.capabilities.mcp.network import validate_remote_mcp_url
from core.capabilities.mcp.oauth import client_identity as oauth_client
from core.capabilities.mcp.oauth import install_flow as oauth_service
from core.capabilities.mcp.oauth.token_storage import OAuthBundleStorage
from core.capabilities.mcp.server_config import server_config
from core.foundation.db.models import AdminMcpServer
from core.foundation.infra.exceptions import BadRequestError, ResourceNotFoundError
from features.marketplace import mcp_curated
from mcp.shared.auth import OAuthToken
from tests.features.marketplace.mcp_marketplace_support import (  # noqa: F401 - fixture
    _private_server,
    _tools,
    db,
    oauth_flow,
)


@asynccontextmanager
async def _fake_redis_env(monkeypatch):
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr("core.foundation.infra.ephemeral.get_redis", lambda **_: fake_redis)
    monkeypatch.setattr("core.foundation.infra.ephemeral.redis_configured", lambda: True)
    try:
        yield fake_redis
    finally:
        oauth_service.process_state().flows.clear()
        await fake_redis.aclose()


def _probe_row(
    server_id: str, display_name: str, *, url: str = "https://mcp.example.test/mcp", headers=None
):
    return AdminMcpServer(
        server_id=server_id,
        display_name=display_name,
        transport="streamable_http",
        url=url,
        headers=headers or {},
        is_enabled=True,
    )


@pytest.mark.asyncio
async def test_http_probe_surfaces_401_instead_of_cancel_scope_noise(db, monkeypatch):
    request = httpx2.Request("POST", "https://mcp.example.test/mcp")
    unauthorized = httpx2.HTTPStatusError(
        "401 Unauthorized", request=request, response=httpx2.Response(401, request=request)
    )

    async def discover(name, cfg):
        raise BaseExceptionGroup(
            "MCP request failed",
            [unauthorized, asyncio.CancelledError("Cancelled via cancel scope")],
        )

    monkeypatch.setattr(probe, "discover_tools", discover)
    ok, error = await probe.probe_mcp_connectivity(
        _probe_row("unauthorized_probe", "Unauthorized Probe")
    )
    assert ok is False
    assert error == "远端 MCP 返回 401 Unauthorized，请检查鉴权设置和 Token"
    assert "cancel scope" not in error.lower()


def test_runtime_query_credentials_are_encrypted_and_never_sent_as_headers():
    encrypted = encrypt_mcp_headers({mcp_query_secret_storage_key("key"): "amap-secret"})
    assert "amap-secret" not in str(encrypted) and mask_mcp_headers(encrypted) == {}
    runtime_url, runtime_headers = materialize_mcp_http_connection(
        "https://mcp.amap.com/mcp?locale=zh-CN", decrypt_mcp_headers(encrypted)
    )
    assert (
        runtime_url == "https://mcp.amap.com/mcp?locale=zh-CN&key=amap-secret"
        and runtime_headers == {}
    )
    row = _probe_row(
        "amap_private", "Amap", url="https://mcp.amap.com/mcp?locale=zh-CN", headers=encrypted
    )
    runtime_config = server_config(row)
    assert runtime_config["url"] == runtime_url and "headers" not in runtime_config


@pytest.mark.asyncio
async def test_oauth_bundle_is_provider_neutral_and_never_sent_as_header():
    cb = "https://app.example.test/api/v1/mcp-market/oauth/callback"
    storage = OAuthBundleStorage(
        {
            "client_metadata": {"redirect_uris": [cb], "client_name": "HugAgentOS MCP Client"},
            "client_info": {
                "redirect_uris": [cb],
                "client_id": "client-id",
                "token_endpoint_auth_method": "none",
            },
        }
    )
    await storage.set_tokens(
        OAuthToken(
            access_token="oauth-access-secret",
            refresh_token="oauth-refresh-secret",
            expires_in=3600,
        )
    )
    encrypted = encrypt_mcp_headers(
        {mcp_oauth_bundle_storage_key(): json.dumps(storage.bundle, separators=(",", ":"))}
    )
    assert "oauth-access-secret" not in str(encrypted) and mask_mcp_headers(encrypted) == {}
    row = _probe_row("oauth_private", "OAuth MCP", headers=encrypted)
    runtime_config = server_config(row)
    assert "oauth_provider" in runtime_config and "headers" not in runtime_config
    client = make_client(row.server_id, runtime_config)
    assert client.mode == "auto"
    assert client.server.args[1]["oauth_provider"] is runtime_config["oauth_provider"]


@pytest.mark.asyncio
async def test_oauth_callback_and_status_are_shared_without_plaintext_code(monkeypatch):
    async with _fake_redis_env(monkeypatch) as fake_redis:
        flow = oauth_flow(flow_id="mcpoauth_test", status="waiting_for_user")
        await oauth_service.store_flow_status(flow)
        oauth_service.process_state().flows.pop(
            flow.flow_id, None
        )  # simulate callback landing on another worker
        await oauth_service.complete_callback(
            flow.flow_id, code="short-lived-authorization-code", state="oauth-state"
        )
        callback_raw = await fake_redis.get(oauth_service.callback_key(flow.flow_id))
        assert "short-lived-authorization-code" not in callback_raw
        assert (await oauth_service.get_flow_status(flow.flow_id, owner_user_id="u1"))[
            "status"
        ] == "processing_callback"


@pytest.mark.asyncio
async def test_oauth_start_hands_back_before_discovery_finishes(db, monkeypatch):
    """Slow authorization-URL discovery must keep the flow pollable, never fail the install."""
    async with _fake_redis_env(monkeypatch):
        monkeypatch.setattr(
            "core.capabilities.mcp.oauth.install_flow.DISCOVERY_GRACE_SECONDS", 0.05
        )
        mcp_curated.ensure_curated_market_items(db)

        async def slow_discovery(flow):
            await asyncio.sleep(0.3)
            flow.authorization_url = "https://provider.example.test/authorize?code_challenge=x"
            flow.status = "waiting_for_user"
            await oauth_service.store_flow_status(flow)
            flow.ready.set()

        monkeypatch.setattr(oauth_service, "run_flow", slow_discovery)
        started = await oauth_service.start_oauth_install(
            slug="gitlab-official",
            owner_user_id="u1",
            installed_by="u1",
            auth_method="oauth2",
            credentials={},
            api_base="https://app.example.test/api",
        )
        assert started["status"] == "starting" and started["authorization_url"] == ""
        await asyncio.sleep(0.4)
        status = await oauth_service.get_flow_status(started["flow_id"], owner_user_id="u1")
        assert status["status"] == "waiting_for_user"
        assert status["authorization_url"].startswith("https://provider.example.test/authorize")


@pytest.mark.asyncio
async def test_oauth_cancel_marks_flow_failed_and_wakes_worker(monkeypatch):
    async with _fake_redis_env(monkeypatch):
        flow = oauth_flow(flow_id="mcpoauth_cancel", status="waiting_for_user")
        oauth_service.process_state().flows[flow.flow_id] = flow
        await oauth_service.store_flow_status(flow)
        status = await oauth_service.cancel_flow(flow.flow_id, owner_user_id="u1")
        assert status["status"] == "failed" and status["error"] == "OAuth 登录已取消"
        assert flow.callback_received.is_set()
        with pytest.raises(ResourceNotFoundError):
            await oauth_service.cancel_flow(flow.flow_id, owner_user_id="u2")


@pytest.mark.parametrize(
    "public_base,is_prod,headers,netloc,expected",
    [
        (
            "",
            False,
            {"origin": "https://app.example.test", "host": "attacker.invalid"},
            "attacker.invalid",
            "https://app.example.test/api/v1/mcp-market/oauth/callback",
        ),
        (
            "http://app.example.test/api",
            True,
            {},
            "ignored.example.test",
            "http://app.example.test/api/v1/mcp-market/oauth/callback",
        ),
    ],
    ids=["browser_origin", "configured_http_in_prod"],
)
def test_oauth_callback_url_resolution(
    monkeypatch, public_base, is_prod, headers, netloc, expected
):
    monkeypatch.setattr(
        oauth_client,
        "settings",
        SimpleNamespace(
            server=SimpleNamespace(mcp_oauth_public_base_url=public_base, is_prod=is_prod)
        ),
    )
    request = SimpleNamespace(headers=headers, url=SimpleNamespace(netloc=netloc))
    assert oauth_client.callback_url(oauth_client.public_api_base(request)) == expected


def test_legacy_plaintext_headers_are_encrypted_once(db):
    row = _private_server(db)
    row.headers = {"Authorization": "Bearer legacy"}
    db.commit()
    assert encrypt_legacy_mcp_headers(db) == 1
    db.refresh(row)
    assert decrypt_mcp_headers(row.headers) == {"Authorization": "Bearer legacy"}
    assert "legacy" not in str(row.headers)
    assert encrypt_legacy_mcp_headers(db) == 0


_LOCAL = "本机、内网或保留地址"
_OPEN = {"allow_private_network": True, "require_https": False}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url, options, dns, public_dns, error",
    [
        ("https://127.0.0.1/mcp", {}, None, None, _LOCAL),
        ("http://example.com/mcp", {}, ["8.8.8.8"], None, "HTTPS"),
        ("https://example.com/mcp", {}, ["8.8.8.8"], None, None),
        ("http://example.com/mcp", {"require_https": False}, ["8.8.8.8"], None, None),
        ("http://127.0.0.1/mcp", {"require_https": False}, None, None, _LOCAL),
        # Private ranges open only on request; metadata, wildcard and multicast never do.
        ("http://10.10.0.8/mcp", _OPEN, None, None, None),
        ("http://192.168.1.9/mcp", _OPEN, None, None, None),
        ("http://0.0.0.0/mcp", _OPEN, None, None, _LOCAL),
        ("http://169.254.169.254/mcp", _OPEN, None, None, _LOCAL),
        ("http://224.0.0.1/mcp", _OPEN, None, None, _LOCAL),
        # A TUN proxy answers with fake addresses: public DNS decides, but only for those ranges.
        ("https://198.18.0.1/mcp", {}, None, None, _LOCAL),
        ("https://example.com/mcp", {}, ["198.18.0.42"], {"8.8.8.8"}, None),
        ("https://example.com/mcp", {}, ["198.18.0.43", "fdfe:dcba:9876::1b"], {"8.8.8.8"}, None),
        ("https://example.com/mcp", {}, ["fc00::2"], {"8.8.8.8"}, None),
        ("https://example.com/mcp", {}, ["fd00::1"], {"8.8.8.8"}, _LOCAL),
        ("https://example.com/mcp", {}, ["fdfe:dcba:9877::1"], {"8.8.8.8"}, _LOCAL),
        (
            "https://example.com/mcp",
            {},
            ["fdfe:dcba:9876::1b"],
            {"10.0.0.1"},
            "公共 DNS 安全复核失败",
        ),
    ],
)
async def test_remote_url_guard(monkeypatch, url, options, dns, public_dns, error):
    if dns is not None:
        answers = [
            (
                (socket.AF_INET6, socket.SOCK_STREAM, 6, "", (ip, 443, 0, 0))
                if ":" in ip
                else (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))
            )
            for ip in dns
        ]
        monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: answers)
    monkeypatch.setattr(network, "_resolve_public_dns_via_doh", AsyncMock(return_value=public_dns))
    if error is None:
        await validate_remote_mcp_url(url, **options)
    else:
        with pytest.raises(BadRequestError, match=error):
            await validate_remote_mcp_url(url, **options)


@pytest.mark.asyncio
@pytest.mark.parametrize("allow_private_network", [False, True])
async def test_self_service_mcp_uses_private_network_deployment_setting(
    db, monkeypatch, allow_private_network
):
    validation = {}

    async def _validate(url, **kwargs):
        validation.update(url=url, **kwargs)

    async def _probe(row, **_options):
        row.tools_json = _tools("search")
        return True, ""

    monkeypatch.setattr(me_capability_routes, "_require_flag", lambda *args: None)
    monkeypatch.setattr(me_capability_routes, "validate_remote_mcp_url", _validate)
    monkeypatch.setattr(me_capability_routes, "probe_mcp_connectivity", _probe)
    monkeypatch.setattr(
        me_capability_routes,
        "settings",
        SimpleNamespace(
            server=SimpleNamespace(mcp_self_service_allow_private_network=allow_private_network)
        ),
    )
    await me_capability_routes.create_my_mcp_server(
        me_capability_routes.CreateUserMcpRequest(
            display_name="Private MCP", url="http://10.10.0.8/mcp"
        ),
        user=SimpleNamespace(user_id="u1"),
    )
    assert validation == {
        "url": "http://10.10.0.8/mcp",
        "allow_private_network": allow_private_network,
        "require_https": False,
    }
