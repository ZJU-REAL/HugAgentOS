"""Desktop startup and authenticated cloud forwarding contracts."""
from features.desktop.bridge import identity as bridge_identity

import json
from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, inspect, text


def test_local_startup_provisions_separate_store(tmp_path, monkeypatch):
    from features.desktop.auth import bridge as desktop_bridge  # noqa: F401 - import before replacing settings
    from features.hosted_apps import config as application_hosting
    from core.foundation.config import settings as config
    from core.foundation.db import engine as platform
    from features.hosted_apps import store

    monkeypatch.setattr(
        config,
        "settings",
        SimpleNamespace(
            deploy=SimpleNamespace(is_local=True),
            storage=SimpleNamespace(root=tmp_path),
            db=SimpleNamespace(pool_timeout=5),
        ),
    )
    monkeypatch.setattr(
        application_hosting, "application_hosting_settings", SimpleNamespace(database_url="")
    )
    monkeypatch.setattr(platform, "DATABASE_URL", "sqlite:///" + str(tmp_path / "platform.sqlite"))
    monkeypatch.setattr('features.desktop.auth.bridge.bridge_enabled', lambda: False)
    store.application_engine.cache_clear()
    try:
        store.initialize_local_store()
        engine = store.application_engine()
        store.require_store(engine)
        assert engine.url.database == str(tmp_path / "applications.sqlite")
        with engine.begin() as connection:
            connection.execute(
                store.applications.insert(),
                dict(
                    id="persist", user_id="owner", title="Persist", tables={}, tools=[],
                    mcp_enabled=False, created_at=datetime.now(),
                ),
            )
        store.initialize_local_store()
        with engine.connect() as connection:
            assert connection.scalar(text("SELECT title FROM hosted_applications")) == "Persist"
    finally:
        if store.application_engine.cache_info().currsize:
            store.application_engine().dispose()
        store.application_engine.cache_clear()


def test_cloud_startup_does_not_provision(monkeypatch):
    from features.desktop.auth import bridge as desktop_bridge  # noqa: F401 - import before replacing settings
    from core.foundation.config import settings as config
    from features.hosted_apps import store

    monkeypatch.setattr(config, "settings", SimpleNamespace(deploy=SimpleNamespace(is_local=False)))
    monkeypatch.setattr(
        store, "application_engine", lambda: pytest.fail("cloud provisioning forbidden")
    )
    store.initialize_local_store()


@pytest.mark.parametrize("tool", ["manage_application", "publish_mcp"])
async def test_desktop_callback_forwards_identity_without_local_write(monkeypatch, tool):
    from features.hosted_apps.api import application_transports as routes
    from features.hosted_apps.schema import InternalMCPPublish, InternalOperation

    calls = []

    async def forward(name, arguments, **identity):
        calls.append((name, arguments, identity))
        return {"ok": True, "id": "cloud-app"}

    monkeypatch.setattr("features.desktop.auth.bridge.bridge_enabled", lambda: True)
    monkeypatch.setattr("features.sites.api.internal_site_auth._check_internal_token", lambda _: None)
    monkeypatch.setattr("features.sites.desktop_publish.forward_local_site_tool", forward)
    monkeypatch.setattr(
        routes, "perform_operation", lambda *args: pytest.fail("local write forbidden")
    )
    identity = {"user_id": "owner", "chat_id": "local-chat"}
    if tool == "publish_mcp":
        find = {"name": "find", "description": "Find", "table": "names", "fields": ["name"]}
        body = InternalMCPPublish(**identity, app_id="a" * 32, tools=[find])
        result = await routes.internal_publish_mcp(body, x_internal_token="test")
        arguments = body.model_dump(exclude={"user_id", "chat_id"})
    else:
        payload = {"title": "Form", "site_id": "cloud-site"}
        body = InternalOperation(**identity, action="create", payload=payload)
        result = await routes.internal_operation(body, x_internal_token="test")
        arguments = {"action": "create", "payload": body.payload, "app_id": ""}
    assert result["data"]["id"] == "cloud-app"
    assert calls == [(tool, arguments, identity)]


def test_local_retirement_is_idempotent_and_verifies_archive(tmp_path):
    from core.foundation.db.upgrades.site_storage_retirement import retire_site_storage

    engine = create_engine("sqlite:///" + str(tmp_path / "old.sqlite"))
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE site_kv (site_id TEXT, k TEXT, v TEXT)")
        connection.exec_driver_sql("INSERT INTO site_kv VALUES ('old', 'name', '中文')")
    directory = tmp_path / "archives"
    assert retire_site_storage(engine, directory) is None
    assert inspect(engine).has_table("site_kv")
    from core.foundation.db.upgrades.site_storage_retirement import digest as _digest

    receipt = directory / "kv-to-sql-test"
    receipt.mkdir(parents=True)
    payload = {"site_kv": [{"site_id": "old", "k": "name", "v": "中文"}]}
    (receipt / "receipt.json").write_text(
        json.dumps(
            {"verified": True, "legacy_sha256": _digest(payload), "sites": [{"site_id": "old"}]}
        )
    )
    archive = retire_site_storage(engine, directory)
    assert not inspect(engine).has_table("site_kv")
    assert json.loads(archive.read_text(encoding="utf-8"))["tables"]["site_kv"][0]["v"] == "中文"
    assert retire_site_storage(engine, tmp_path / "archives") is None
    assert len(list((tmp_path / "archives").glob("*.json"))) == 1


def test_pending_local_migration_preserves_rows(tmp_path):
    from core.foundation.db.upgrades.site_storage_retirement import retire_site_storage

    engine = create_engine("sqlite:///" + str(tmp_path / "old.sqlite"))
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE site_kv (v TEXT)")
        connection.exec_driver_sql("INSERT INTO site_kv VALUES ('keep')")
    blocked = tmp_path / "not-directory"
    blocked.write_text("blocked")
    assert retire_site_storage(engine, blocked) is None
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT v FROM site_kv")) == "keep"


@pytest.mark.asyncio
async def test_cloud_gateway_mcp_receipt_is_localized(monkeypatch):
    import httpx
    from core.agent.mcp.gateway.cloud_gateway import GatewayEndpoint, GatewayMCPTool
    from tests.features.desktop.capabilities.test_runtime_recovery import state

    monkeypatch.setattr('features.desktop.capabilities.paths.capabilities_enabled', lambda: True)
    st = state("cloud-user")
    monkeypatch.setattr(bridge_identity, 'get_state', lambda: st)

    def cloud(request):
        assert request.headers["authorization"] == "Bearer " + st["token"]
        text = json.dumps({"url": "/applications-mcp/app", "token": "test"})
        return httpx.Response(200, json={"data": {"content": [{"type": "text", "text": text}]}})

    tool = GatewayMCPTool({"name": "manage_application", "inputSchema": {"type": "object"}}, GatewayEndpoint(server="sites-site_publish", plugin="sites", invoke_url=st["cloud_base"] + "/api/v1/desktop/capability/gateway/sites-site_publish/call", schema_hash="a" * 64, timeout=10, headers={"Authorization": "Bearer " + st["token"]}, transport=httpx.MockTransport(cloud)))
    result = await tool(action="publish_mcp", app_id="app", payload={"tools": []})
    assert json.loads(result.content[0].text)["url"] == "https://cloud.example/applications-mcp/app"
