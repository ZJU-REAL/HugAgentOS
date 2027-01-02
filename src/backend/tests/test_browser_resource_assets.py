import time
from types import SimpleNamespace
import httpx
from sqlalchemy import MetaData, create_engine, text
from sqlalchemy.orm import Session
from core.foundation.db.models.plugin_resource import PluginResource, PluginResourceAssetTicket
from core.capabilities.plugin_resources import store
from core.foundation.db.upgrades.schema_reconcile import reconcile_metadata_schema
from tests.db_support import memory_engine, session_factory, share_factory
from tests.http_support import make_api_app

async def test_opaque_iframe_assets_use_revocable_ticket_without_session_cookie(monkeypatch, tmp_path):
    from api.routes.v1 import plugin_resources
    from core.foundation.auth.login import session
    from core.foundation.config.settings import settings
    from core.capabilities.plugin_resources.workers import service
    from core.capabilities.plugin_resources import installation
    monkeypatch.setenv("PLUGIN_RESOURCE_SECRET_KEY", "isolated-asset-ticket-fixture")
    monkeypatch.setattr(session, "_use_memory_store", lambda: True)
    token = await session.create_session({"user_id": "owner", "user_center_id": "owner", "username": "test"})
    engine = memory_engine(tables=[PluginResource.__table__, PluginResourceAssetTicket.__table__])
    share_factory(monkeypatch, session_factory(engine))
    db = Session(engine)
    row = PluginResource(resource_id="resource", user_id="owner", chat_id="chat",
        install_id="install", revision="revision", slug="fixture", module_id="module",
        scope="cloud", descriptor="", status="active", created_at=time.time(), expires_at=time.time()+100)
    db.add(row); db.commit()
    context = {"headers": {"cookie": settings.session.cookie_name+"="+token}, "path": "/asset-ticket", "method": "POST"}
    ticket = store.asset_ticket(db, row, context)
    web = tmp_path / "web"; web.mkdir()
    (web / "index.html").write_text('<script src="main.js"></script>')
    (web / "main.js").write_text('window.loaded = true;')
    monkeypatch.setattr(installation, "resolve", lambda *args: SimpleNamespace(package=tmp_path))
    monkeypatch.setattr(service, "authorized", lambda database, resource, owner: store.get(database, resource, owner))
    app = make_api_app(plugin_resources.router, db_session=db, monkeypatch=monkeypatch)
    prefix = "/v1/plugin-resource-assets/cloud/" + ticket
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            for asset in ("index.html", "main.js"):
                response = await client.get(prefix+"/"+asset, headers={"Origin": "null"})
                assert response.status_code == 200
                assert response.headers["cache-control"] == "no-store"
                assert "connect-src 'none'" in response.headers["content-security-policy"]
            assert (await client.get(prefix.replace("/cloud/", "/local/")+"/main.js")).status_code == 409
            assert (await client.get(prefix.replace(ticket, ticket+"invalid")+"/main.js")).status_code == 404
            assert (await client.get(prefix+"/../outside.txt")).status_code != 200
            await session.revoke_session(token)
            assert (await client.get(prefix+"/main.js")).status_code == 401
    finally:
        db.close()
        await session.revoke_session(token)


def test_asset_capability_urls_are_redacted_from_application_logs():
    from api.middleware.logging import sanitize_log
    assert sanitize_log("/v1/plugin-resource-assets/cloud/private-ticket/browser/main.js") == (
        "/v1/plugin-resource-assets/cloud/[redacted]/browser/main.js")


def test_existing_sqlite_asset_tickets_gain_a_safe_authentication_default():
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE plugin_resource_asset_tickets (digest VARCHAR(64) PRIMARY KEY, resource_id VARCHAR(64) NOT NULL, user_id VARCHAR(64) NOT NULL, expires_at FLOAT NOT NULL)"))
        connection.execute(text("INSERT INTO plugin_resource_asset_tickets VALUES ('legacy','resource','owner',9999999999)"))
    metadata = MetaData()
    PluginResourceAssetTicket.__table__.to_metadata(metadata)
    reconcile_metadata_schema(engine, metadata)
    with Session(engine) as db:
        assert db.get(PluginResourceAssetTicket, "legacy").auth_enc == ""
