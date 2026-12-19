from __future__ import annotations

from core.capabilities.mcp import oauth_client
from core.harness.registry import mcp_clients
from mcp.types import Tool
from tests.features.marketplace.mcp_marketplace_support import (
    AdminMcpServer,
    BadRequestError,
    McpServerConfigService,
    OAuthBundleStorage,
    OAuthToken,
    Path,
    ResourceNotFoundError,
    SimpleNamespace,
    _fake_redis_env,
    _private_server,
    _tools,
    asyncio,
    db,
    decrypt_mcp_headers,
    encrypt_legacy_mcp_headers,
    encrypt_mcp_headers,
    importlib,
    json,
    make_client,
    management,
    mask_mcp_headers,
    materialize_mcp_http_connection,
    mcp_curated,
    mcp_oauth_bundle_storage_key,
    mcp_query_secret_storage_key,
    me_capability_routes,
    oauth_service,
    pytest,
    socket,
    validate_remote_mcp_url,
)


def _probe_row(server_id: str, display_name: str, *, url: str = "https://mcp.example.test/mcp", headers=None):
    return AdminMcpServer(
        server_id=server_id,
        display_name=display_name,
        transport="streamable_http",
        url=url,
        headers=headers or {},
        is_enabled=True,
    )


def _oauth_flow(flow_id: str):
    return oauth_service.OAuthInstallFlow(
        flow_id=flow_id,
        slug="gitlab-official",
        owner_user_id="u1",
        installed_by="u1",
        auth_method="oauth2",
        credentials={},
        callback_url="https://app.example.test/api/v1/mcp-market/oauth/callback",
        status="waiting_for_user",
    )


@pytest.mark.asyncio
async def test_http_probe_releases_its_discovery_resource(db, monkeypatch):
    calls = []

    class Resource:
        descriptors = [Tool(name="search", description="Search", input_schema={"type": "object"})]

        async def close(self):
            calls.append("closed")

    async def discover(name, cfg):
        calls.append(name)
        return Resource()

    monkeypatch.setattr(mcp_clients, "discover_tools", discover)
    row = _probe_row("probe", "Probe")
    ok, error = await management.probe_mcp_connectivity(row)
    assert ok and not error
    assert calls == ["probe", "closed"]
    assert row.tools_json[0]["name"] == "search"


@pytest.mark.asyncio
async def test_http_probe_surfaces_401_instead_of_cancel_scope_noise(db, monkeypatch):
    import httpx2

    request = httpx2.Request("POST", "https://mcp.example.test/mcp")
    unauthorized = httpx2.HTTPStatusError("401 Unauthorized", request=request, response=httpx2.Response(401, request=request))

    async def discover(name, cfg):
        raise BaseExceptionGroup("MCP request failed", [unauthorized, asyncio.CancelledError("Cancelled via cancel scope")])

    monkeypatch.setattr(mcp_clients, "discover_tools", discover)
    ok, error = await management.probe_mcp_connectivity(_probe_row("unauthorized_probe", "Unauthorized Probe"))
    assert ok is False
    assert error == "远端 MCP 返回 401 Unauthorized，请检查鉴权设置和 Token"
    assert "cancel scope" not in error.lower()


def test_ce_metadata_contains_mcp_market_auth_without_ee_dependency():
    project_root = Path(__file__).resolve().parents[5]
    module_path = project_root / "ce/overlay/src/backend/core/db/personal_schema.py"
    if not module_path.exists():
        module_path = project_root / "src/backend/core/db/personal_schema.py"
    spec = importlib.util.spec_from_file_location("ce_edition_tables_test", module_path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    metadata = module.ce_metadata()
    assert "mcp_market_items" in metadata.tables
    assert "auth_config" in metadata.tables["mcp_market_versions"].columns
    assert "auth_config" in metadata.tables["mcp_market_submissions"].columns


def test_header_credentials_are_encrypted_and_masked():
    encrypted = encrypt_mcp_headers({"Authorization": "Bearer top-secret"})
    assert encrypted["Authorization"].startswith("enc:v1:")
    assert "top-secret" not in encrypted["Authorization"]
    assert decrypt_mcp_headers(encrypted) == {"Authorization": "Bearer top-secret"}
    assert mask_mcp_headers(encrypted) == {"Authorization": "***"}


def test_runtime_query_credentials_are_encrypted_and_never_sent_as_headers():
    encrypted = encrypt_mcp_headers({mcp_query_secret_storage_key("key"): "amap-secret"})
    assert "amap-secret" not in str(encrypted) and mask_mcp_headers(encrypted) == {}
    runtime_url, runtime_headers = materialize_mcp_http_connection(
        "https://mcp.amap.com/mcp?locale=zh-CN", decrypt_mcp_headers(encrypted)
    )
    assert runtime_url == "https://mcp.amap.com/mcp?locale=zh-CN&key=amap-secret" and runtime_headers == {}
    row = _probe_row("amap_private", "Amap", url="https://mcp.amap.com/mcp?locale=zh-CN", headers=encrypted)
    runtime_config = McpServerConfigService.get_instance()._row_to_config(row)
    assert runtime_config["url"] == runtime_url and "headers" not in runtime_config


@pytest.mark.asyncio
async def test_oauth_bundle_is_provider_neutral_and_never_sent_as_header():
    cb = "https://app.example.test/api/v1/mcp-market/oauth/callback"
    storage = OAuthBundleStorage(
        {
            "client_metadata": {"redirect_uris": [cb], "client_name": "HugAgentOS MCP Client"},
            "client_info": {"redirect_uris": [cb], "client_id": "client-id", "token_endpoint_auth_method": "none"},
        }
    )
    await storage.set_tokens(
        OAuthToken(access_token="oauth-access-secret", refresh_token="oauth-refresh-secret", expires_in=3600)
    )
    encrypted = encrypt_mcp_headers(
        {mcp_oauth_bundle_storage_key(): json.dumps(storage.bundle, separators=(",", ":"))}
    )
    assert "oauth-access-secret" not in str(encrypted) and mask_mcp_headers(encrypted) == {}
    row = _probe_row("oauth_private", "OAuth MCP", headers=encrypted)
    runtime_config = McpServerConfigService.get_instance()._row_to_config(row)
    assert "oauth_provider" in runtime_config and "headers" not in runtime_config
    client = make_client(row.server_id, runtime_config)
    assert client.mode == "auto"
    assert client.server.args[1]["oauth_provider"] is runtime_config["oauth_provider"]


@pytest.mark.asyncio
async def test_oauth_callback_and_status_are_shared_without_plaintext_code(monkeypatch):
    async with _fake_redis_env(monkeypatch) as fake_redis:
        flow = _oauth_flow("mcpoauth_test")
        await oauth_service.store_flow_status(flow)
        oauth_service.process_state().flows.pop(flow.flow_id, None)  # simulate callback landing on another worker
        await oauth_service.complete_callback(flow.flow_id, code="short-lived-authorization-code", state="oauth-state")
        callback_raw = await fake_redis.get(oauth_service.callback_key(flow.flow_id))
        assert "short-lived-authorization-code" not in callback_raw
        assert (await oauth_service.get_flow_status(flow.flow_id, owner_user_id="u1"))["status"] == "processing_callback"


@pytest.mark.asyncio
async def test_oauth_start_hands_back_before_discovery_finishes(db, monkeypatch):
    """Slow authorization-URL discovery must keep the flow pollable, never fail the install."""
    async with _fake_redis_env(monkeypatch):
        monkeypatch.setattr("core.capabilities.mcp.oauth.DISCOVERY_GRACE_SECONDS", 0.05)
        mcp_curated.ensure_curated_market_items(db)

        async def slow_discovery(flow):
            await asyncio.sleep(0.3)
            flow.authorization_url = "https://provider.example.test/authorize?code_challenge=x"
            flow.status = "waiting_for_user"
            await oauth_service.store_flow_status(flow)
            flow.ready.set()

        monkeypatch.setattr(oauth_service, "run_flow", slow_discovery)
        started = await oauth_service.start_oauth_install(
            slug="gitlab-official", owner_user_id="u1", installed_by="u1",
            auth_method="oauth2", credentials={}, api_base="https://app.example.test/api",
        )
        assert started["status"] == "starting" and started["authorization_url"] == ""
        await asyncio.sleep(0.4)
        status = await oauth_service.get_flow_status(started["flow_id"], owner_user_id="u1")
        assert status["status"] == "waiting_for_user"
        assert status["authorization_url"].startswith("https://provider.example.test/authorize")


@pytest.mark.asyncio
async def test_oauth_cancel_marks_flow_failed_and_wakes_worker(monkeypatch):
    async with _fake_redis_env(monkeypatch):
        flow = _oauth_flow("mcpoauth_cancel")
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
        ("", False, {"origin": "https://app.example.test", "host": "attacker.invalid"}, "attacker.invalid", "https://app.example.test/api/v1/mcp-market/oauth/callback"),
        ("http://app.example.test/api", True, {}, "ignored.example.test", "http://app.example.test/api/v1/mcp-market/oauth/callback"),
    ],
    ids=["browser_origin", "configured_http_in_prod"],
)
def test_oauth_callback_url_resolution(monkeypatch, public_base, is_prod, headers, netloc, expected):
    monkeypatch.setattr(
        oauth_client, "settings",
        SimpleNamespace(server=SimpleNamespace(mcp_oauth_public_base_url=public_base, is_prod=is_prod)),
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


@pytest.mark.asyncio
async def test_remote_url_security_blocks_private_and_accepts_public_dns(monkeypatch):
    with pytest.raises(BadRequestError):
        await validate_remote_mcp_url("https://127.0.0.1/mcp")
    with pytest.raises(BadRequestError):
        await validate_remote_mcp_url("http://example.com/mcp")
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))])
    await validate_remote_mcp_url("https://example.com/mcp")


@pytest.mark.asyncio
async def test_remote_url_security_allows_public_http_when_requested(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 80))])
    await validate_remote_mcp_url("http://example.com/mcp", require_https=False)
    with pytest.raises(BadRequestError, match="本机、内网或保留地址"):
        await validate_remote_mcp_url("http://127.0.0.1/mcp", require_https=False)


@pytest.mark.asyncio
@pytest.mark.parametrize("address", ["127.0.0.1", "10.10.0.8", "172.18.0.12", "192.168.1.9"])
async def test_remote_url_security_allows_trusted_private_networks_when_enabled(address):
    await validate_remote_mcp_url(f"http://{address}/mcp", allow_private_network=True, require_https=False)


@pytest.mark.asyncio
@pytest.mark.parametrize("address", ["0.0.0.0", "169.254.169.254", "224.0.0.1"])
async def test_remote_url_security_keeps_high_risk_ranges_blocked_when_private_enabled(address):
    with pytest.raises(BadRequestError, match="本机、内网或保留地址"):
        await validate_remote_mcp_url(f"http://{address}/mcp", allow_private_network=True, require_https=False)


@pytest.mark.asyncio
@pytest.mark.parametrize("allow_private_network", [False, True])
async def test_self_service_mcp_uses_private_network_deployment_setting(db, monkeypatch, allow_private_network):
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
        me_capability_routes, "settings",
        SimpleNamespace(server=SimpleNamespace(mcp_self_service_allow_private_network=allow_private_network)),
    )
    await me_capability_routes.create_my_mcp_server(
        me_capability_routes.CreateUserMcpRequest(display_name="Private MCP", url="http://10.10.0.8/mcp"),
        user=SimpleNamespace(user_id="u1"),
    )
    assert validation == {
        "url": "http://10.10.0.8/mcp",
        "allow_private_network": allow_private_network,
        "require_https": False,
    }
