"""Conversation publication installs one private, usable MCP without exposing secrets."""

import asyncio

import httpx
import pytest
from tests.features.hosted_apps.test_application_hosting import create, data, hosted, mcp_tool, table


def rpc(method, params=None):
    return {"jsonrpc": "2.0", "id": 1, "method": method, **({"params": params} if params else {})}


@pytest.fixture
def personal(hosted, monkeypatch):
    from features.hosted_apps.api import application_transports

    client, _ = hosted
    client.app.include_router(application_transports.internal_router)
    client.app.include_router(application_transports.mcp_router)
    monkeypatch.setattr('features.sites.api.internal_site_auth._check_internal_token', lambda _: None)
    monkeypatch.setattr(
        "core.foundation.auth.capabilities.resolve_user_capabilities", lambda *a: {"can_add_mcp": True}
    )

    # The real protocol adapter is exercised in-process instead of opening a test port.
    async def probe(row, db=None, **kwargs):
        from core.capabilities.mcp.connection import decrypt_mcp_headers

        headers = decrypt_mcp_headers(row.headers)
        headers.update({"Accept": "application/json, text/event-stream"})
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=client.app),
            base_url="http://testserver",
            headers=headers,
        ) as transport:
            params = {
                "protocolVersion": "2025-03-26", "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            }
            init = await transport.post(row.url, json=rpc("initialize", params))
            if init.status_code != 200:
                return False, "protocol initialize failed"
            tools = await transport.post(row.url, json=rpc("tools/list"))
            row.tools_json = tools.json()["result"]["tools"]
        return True, ""

    monkeypatch.setattr('core.capabilities.mcp.probe.probe_mcp_connectivity', probe)
    monkeypatch.setattr('core.capabilities.mcp.cache_refresh.refresh_mcp_caches', lambda: None)
    return client, client.app.state.sessions


def publish(client, app_id, **changes):
    return client.post(
        "/v1/internal/applications/publish-mcp",
        json={
            "user_id": "owner",
            "app_id": app_id,
            "tools": [mcp_tool("find_entries")],
            **changes,
        },
    )


def test_conversation_publishes_private_mcp_and_updates_same_entry(personal):
    from core.foundation.db.models import AdminMcpServer
    from core.capabilities.mcp.connection import decrypt_mcp_headers

    client, factory = personal
    app_id = create(client)
    table(client, app_id)
    first = data(publish(client, app_id))
    assert first["installed"] is True
    assert "token" not in first and "headers" not in first
    with factory() as db:
        row = db.get(AdminMcpServer, first["server_id"])
        assert row.owner_user_id == "owner" and row.is_enabled
        assert row.headers["Authorization"].startswith("enc:v1:")
        old_auth = decrypt_mcp_headers(row.headers)
        assert row.tools_json[0]["name"] == "find_entries"
    second = data(publish(client, app_id))
    assert second["server_id"] == first["server_id"]
    assert second["version"] == first["version"] + 1
    assert client.post(first["url"], headers=old_auth, json={}).status_code == 401
    with factory() as db:
        assert db.query(AdminMcpServer).count() == 1
        auth = decrypt_mcp_headers(db.get(AdminMcpServer, first["server_id"]).headers)
    response = client.post(
        first["url"],
        headers={**auth, "Accept": "application/json, text/event-stream"},
        json=rpc("tools/call", {"name": "find_entries", "arguments": {}}),
    )
    assert response.status_code == 200
    assert response.json()["result"]["isError"] is False
    assert client.delete(f"/v1/applications/{app_id}/mcp").status_code == 200
    with factory() as db:
        row = db.get(AdminMcpServer, first["server_id"])
        assert not row.is_enabled and not row.headers
    assert client.post(first["url"], headers=auth, json={}).status_code == 401


def test_permission_and_owner_rejected_before_publication(personal, monkeypatch):
    from core.foundation.db.models import AdminMcpServer

    client, factory = personal
    app_id = create(client)
    table(client, app_id)
    monkeypatch.setattr("core.foundation.auth.capabilities.resolve_user_capabilities", lambda *a: {})
    assert publish(client, app_id).status_code == 403
    assert data(client.get(f"/v1/applications/{app_id}"))["mcp_enabled"] is False
    monkeypatch.setattr(
        "core.foundation.auth.capabilities.resolve_user_capabilities", lambda *a: {"can_add_mcp": True}
    )
    assert publish(client, app_id, user_id="other").status_code == 404
    assert data(client.get(f"/v1/applications/{app_id}"))["mcp_version"] == 0
    with factory() as db:
        assert db.query(AdminMcpServer).count() == 0


def test_failed_probe_leaves_disabled_connection_and_retry_repairs(personal, monkeypatch):
    from core.foundation.db.models import AdminMcpServer
    from core.capabilities.mcp import probe as mcp_probe

    client, factory = personal
    app_id = create(client)
    table(client, app_id)
    probe = mcp_probe.probe_mcp_connectivity

    async def fail(*args, **kwargs):
        return False, "private-diagnostic-secret"

    monkeypatch.setattr(mcp_probe, "probe_mcp_connectivity", fail)
    failed = data(publish(client, app_id))
    assert failed["installed"] is False and failed["connection_verified"] is False
    assert "private-diagnostic-secret" not in str(failed) and "token" not in failed
    with factory() as db:
        row = db.get(AdminMcpServer, failed["server_id"])
        assert not row.is_enabled
    monkeypatch.setattr(mcp_probe, "probe_mcp_connectivity", probe)
    repaired = data(publish(client, app_id))
    assert repaired["installed"] is True and repaired["server_id"] == failed["server_id"]


def test_manual_updates_and_rollback_refresh_personal_credentials(personal):
    from core.foundation.db.models import AdminMcpServer
    from core.capabilities.mcp.connection import decrypt_mcp_headers

    client, factory = personal
    app_id = create(client)
    table(client, app_id)
    receipt = data(publish(client, app_id))
    body = {
        "tools": [mcp_tool("read_names", filters=())]
    }
    updated = data(client.post(f"/v1/applications/{app_id}/mcp", json=body))
    with factory() as db:
        row = db.get(AdminMcpServer, receipt["server_id"])
        assert row.is_enabled and row.tools_json[0]["name"] == "read_names"
        assert decrypt_mcp_headers(row.headers)["Authorization"] == "Bearer " + updated["token"]
    restored = data(client.post(f"/v1/applications/{app_id}/mcp/rollback", json={"version": 1}))
    with factory() as db:
        row = db.get(AdminMcpServer, receipt["server_id"])
        assert row.is_enabled and row.tools_json[0]["name"] == "find_entries"
        assert decrypt_mcp_headers(row.headers)["Authorization"] == "Bearer " + restored["token"]


def test_publish_tool_has_typed_tools_and_requires_injected_identity(monkeypatch):
    from extensions.mcp_servers.site_publish_mcp.server import mcp, publish_mcp

    tool = next(item for item in asyncio.run(mcp.list_tools()) if item.name == "publish_mcp")
    assert set(tool.input_schema["required"]) == {"app_id", "tools"}
    assert "user_id" not in tool.input_schema["properties"]
    assert "ToolDefinition" in tool.input_schema["$defs"]
    assert asyncio.run(publish_mcp("a" * 32, [])) == {"error": "Current user identity is required"}


def test_legacy_conversation_publish_uses_personal_flow_without_token(personal):
    client, _ = personal
    app_id = create(client)
    table(client, app_id)
    response = client.post(
        "/v1/internal/applications/operation",
        json={
            "user_id": "owner",
            "action": "publish_mcp",
            "app_id": app_id,
            "payload": {"tools": [mcp_tool("find_entries", filters=())]},
        },
    )
    receipt = data(response)
    assert receipt["installed"] is True and receipt["connection_verified"] is True
    assert "token" not in receipt


def test_registry_failure_is_partial_and_does_not_expose_secrets(personal, monkeypatch):
    from core.capabilities.mcp import connection

    client, _ = personal
    app_id = create(client)
    table(client, app_id)
    encrypt = connection.encrypt_mcp_headers

    def failure(headers):
        raise RuntimeError("secret-value-must-not-escape")

    monkeypatch.setattr(connection, "encrypt_mcp_headers", failure)
    receipt = data(publish(client, app_id))
    assert receipt["published"] is True and receipt["installed"] is False
    assert "token" not in receipt and "secret-value-must-not-escape" not in str(receipt)
    monkeypatch.setattr(connection, "encrypt_mcp_headers", encrypt)
    assert data(publish(client, app_id))["installed"] is True


def test_concurrent_publications_keep_one_connection_with_latest_credentials(personal):
    from concurrent.futures import ThreadPoolExecutor

    from core.foundation.db.models import AdminMcpServer
    from core.capabilities.mcp.connection import decrypt_mcp_headers

    client, factory = personal
    app_id = create(client)
    table(client, app_id)
    with ThreadPoolExecutor(max_workers=2) as workers:
        receipts = list(workers.map(lambda _: data(publish(client, app_id)), range(2)))
    assert {receipt["version"] for receipt in receipts} == {1, 2}
    assert all(receipt["installed"] for receipt in receipts)
    assert len({receipt["server_id"] for receipt in receipts}) == 1
    with factory() as db:
        assert db.query(AdminMcpServer).count() == 1
        row = db.get(AdminMcpServer, receipts[0]["server_id"])
        assert row.extra_config["hosted_mcp_version"] == 2 and row.is_enabled
        auth = decrypt_mcp_headers(row.headers)
    result = client.post(
        receipts[0]["url"],
        headers={**auth, "Accept": "application/json, text/event-stream"},
        json=rpc("tools/list"),
    )
    assert result.status_code == 200
    assert result.json()["result"]["tools"][0]["name"] == "find_entries"
