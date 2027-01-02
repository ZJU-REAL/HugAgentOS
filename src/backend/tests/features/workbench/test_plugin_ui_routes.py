"""Plugin UI contribution endpoints, driven over HTTP with the real industry plugin installed."""

from __future__ import annotations

import json

import pytest
from core.foundation.db.models import UserShadow

OWNER = "u-ui-routes"
SLUG = "industry-knowledge-center"


@pytest.fixture()
def client(db_session, monkeypatch):
    from api.app import app
    from tests.http_support import app_client, make_user

    db_session.add(
        UserShadow(user_id=OWNER, username="Tester", extra_data={"can_import_plugin": True})
    )
    db_session.commit()
    with app_client(
        app,
        db_session=db_session,
        user=make_user(OWNER, "Tester", user_center_id="c1", email="t@e.com"),
        monkeypatch=monkeypatch,
    ) as c:
        yield c


def _install(db_session):
    from core.capabilities.plugins import management as ps

    return ps.install_plugin(db_session, SLUG, owner_user_id=OWNER)


def _contributions(client):
    resp = client.get("/v1/plugins/ui-contributions")
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]["items"]


def test_contributions_follow_the_installation(client, db_session):
    asset = f"/v1/plugins/{SLUG}/web/chain-overview/index.html"
    data = f"/v1/plugins/{SLUG}/data/node_companies"
    assert _contributions(client) == []
    assert client.get(asset).status_code == client.post(data, json={}).status_code == 404

    installed = f"/v1/plugins/installed/{_install(db_session)['install_id']}"
    (item,) = _contributions(client)
    contributes = item["contributes"]
    assert item["slug"] == SLUG
    assert contributes["tool_views"] and contributes["canvas_views"] and contributes["modules"]

    for enabled in (False, True):
        response = client.patch(installed + "/enable", json={"enabled": enabled})
        assert response.status_code == 200, response.text
        assert bool(_contributions(client)) is enabled
    assert client.delete(installed).status_code == 200
    assert _contributions(client) == []
    assert client.get(asset).status_code == 404


def test_contributions_never_carry_credentials(client, db_session):
    _install(db_session)
    (item,) = _contributions(client)
    blob = json.dumps(item, ensure_ascii=False)
    assert not any(secret in blob for secret in ("auth_token", "Authorization", "{config."))
    source = item["contributes"]["data_sources"][0]
    assert source["id"] == "node_companies" and "chainId" in source["params_schema"]
    assert "url" not in source


def test_data_proxy_rejects_an_undeclared_source(client, db_session):
    _install(db_session)
    resp = client.post(f"/v1/plugins/{SLUG}/data/not_declared", json={})
    assert resp.status_code == 404, resp.text


def test_module_asset_is_locked_down_and_cannot_escape_the_package(client, db_session):
    _install(db_session)
    resp = client.get(f"/v1/plugins/{SLUG}/web/chain-overview/index.html")
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("text/html")
    csp = resp.headers["content-security-policy"]
    assert "connect-src 'none'" in csp and "default-src 'self'" in csp
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert "module:ready" in resp.text
    for attempt in ("../plugin.json", "..%2Fplugin.json", "chain-overview/../../plugin.json"):
        resp = client.get(f"/v1/plugins/{SLUG}/web/{attempt}")
        assert resp.status_code in (403, 404), f"{attempt} -> {resp.status_code}"
        assert "ai_chain_information_mcp" not in resp.text


def test_startup_refresh_backfills_pre_upgrade_installs(client, db_session):
    """Incident: rows installed before the UI contract have NULL ui_contributions, so the
    chain-analysis canvas never auto-opened until the startup refresh backfilled them."""
    from core.foundation.db.models import InstalledPlugin
    from features.workbench.ui.contributions import refresh_builtin_ui_contributions

    row = db_session.get(InstalledPlugin, _install(db_session)["install_id"])
    row.ui_contributions = None
    db_session.commit()
    assert _contributions(client) == []

    assert refresh_builtin_ui_contributions(db_session) >= 1
    (item,) = _contributions(client)
    assert item["slug"] == SLUG and item["contributes"]["canvas_views"]
    assert refresh_builtin_ui_contributions(db_session) == 0
