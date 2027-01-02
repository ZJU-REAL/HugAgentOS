"""Workbench plugin public HTTP seam; isolated fixture DB only."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import pytest
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from api.routes.v1.plugins import router as plugins_router
from core.foundation.db.models import UserShadow
from core.foundation.infra import time as core_time
from core.foundation.infra.exceptions import AppException
from features.workbench.api.workbench import router as workbench_router
from tests.features.workbench.workbench_plugin_support import (
    act_as,
    freeze_datetime,
    import_package,
    package,
    plugin_items,
    use_own_sessions,
)
from tests.http_support import make_api_app, make_user


@pytest.fixture
def client(db_session, monkeypatch, tmp_path):
    monkeypatch.setenv("PLUGIN_ASSET_CACHE_DIR", str(tmp_path / "plugin-assets"))
    db_session.add(UserShadow(user_id="wb07", username="WB07", extra_data={"can_import_plugin": True}))
    db_session.commit()
    app = make_api_app(
        workbench_router,
        plugins_router,
        db_session=db_session,
        user=make_user("wb07", "WB07", email=""),
        monkeypatch=monkeypatch,
    )

    @app.exception_handler(AppException)
    async def app_error(request, error):
        return JSONResponse({"code": error.code}, status_code=error.status_code)

    return TestClient(app)


def upload(client, **kwargs):
    return import_package(client, package(**kwargs))["install_id"]


def launched(client):
    item = plugin_items(client)[0]
    result = client.post("/v1/workbench/applications/" + item["applicationKey"] + "/launch")
    assert result.status_code == 200, result.text
    return result.json()["data"]


def test_ui_only_upload_launch_disable_and_uninstall(client):
    installed = upload(client)
    assert plugin_items(client)[0]["binding"]["installId"] == installed
    launch = launched(client)
    response = client.get(launch["assetPath"])
    assert response.status_code == 200, response.text
    assert "Package page" in response.text
    assert "connect-src 'none'" in response.headers["content-security-policy"]
    assert client.patch(f"/v1/plugins/installed/{installed}/enable", json={"enabled": False}).status_code == 200
    assert plugin_items(client) == []
    assert client.get(launch["assetPath"]).status_code == 404
    assert client.patch(f"/v1/plugins/installed/{installed}/enable", json={"enabled": True}).status_code == 200
    assert plugin_items(client)
    assert client.delete(f"/v1/plugins/installed/{installed}").status_code == 200
    assert not plugin_items(client)


def test_unknown_required_capability_is_not_launchable(client):
    # An invalid UI-only package has no valid contribution and cannot install.
    response = client.post(
        "/v1/plugins/import",
        files={"file": ("plugin.zip", package(required=["dangerous.native"]), "application/zip")},
    )
    assert response.status_code in (400, 422)
    assert plugin_items(client) == []


def test_wrong_user_and_version_cannot_read_package(client, db_session):
    upload(client)
    launch = launched(client)
    assert client.get(launch["assetPath"].replace(launch["revision"], "old-version")).status_code == 409
    act_as(client, "another")
    assert client.get(launch["assetPath"]).status_code == 404
    assert client.post("/v1/workbench/applications/" + launch["applicationKey"] + "/launch").status_code == 404


def test_assets_cannot_escape_or_read_prior_revision(client):
    upload(client)
    path = launched(client)["assetPath"].rsplit("/", 1)[0]
    for relative in ["..%2Fplugin.json", "%2e%2e%2F%2e%2e%2Fplugin.json"]:
        assert client.get(path + "/" + relative).status_code == 404


def test_known_but_unimplemented_required_capability_blocks_launch(client):
    upload(client, required=["canvas.new_tab"])
    item = plugin_items(client)[0]
    assert item["availability"] == {"available": False, "reason": "host_incompatible"}
    result = client.post("/v1/workbench/applications/" + item["applicationKey"] + "/launch")
    assert result.status_code == 409 and result.json()["detail"]["code"] == "host_incompatible"


def test_official_camel_case_capability_survives_import(client):
    upload(client, required=["lifecycle.setDirty"])
    declared = plugin_items(client)[0]["declaration"]["compatibility"]
    assert declared["requiredCapabilities"] == ["lifecycle.setDirty"]


def test_plugin_cannot_borrow_external_id_permission(client, db_session):
    upload(client)
    launch = launched(client)
    user = db_session.get(UserShadow, "wb07")
    user.extra_data = {"allowed_apps": ["reports"]}
    db_session.commit()
    assert plugin_items(client) == []
    assert client.get(launch["assetPath"]).status_code == 404
    assert client.post("/v1/workbench/applications/" + launch["applicationKey"] + "/launch").status_code == 404
    user.extra_data = {"allowed_apps": [launch["applicationKey"]]}
    db_session.commit()
    assert len(plugin_items(client)) == 1
    assert launched(client)["applicationKey"] == launch["applicationKey"]


def test_css_expansion_is_bounded_before_large_allocation(client):
    upload(
        client,
        html='<link rel="stylesheet" href="style.css"><h1>Bounded</h1>',
        assets={
            "web/style.css": "body{background:url(big.png)}" * 1000,
            "web/big.png": b"x" * (8 * 1024 * 1024),
        },
    )
    response = client.get(launched(client)["assetPath"])
    assert response.status_code == 413 and response.json()["detail"]["code"] == "page_too_large"


def test_simultaneous_first_switches_are_atomic(client, db_session, monkeypatch):
    installed = upload(client)
    use_own_sessions(client, db_session, monkeypatch)

    def toggle(value):
        return client.patch(f"/v1/plugins/installed/{installed}/enable", json={"enabled": value}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(toggle, [True, False])) == [200, 200]
    assert toggle(True) == 200
    assert len(plugin_items(client)) == 1
    db_session.expire_all()
    assert db_session.get(UserShadow, "wb07").extra_data == {"can_import_plugin": True}


def test_reinstall_does_not_reuse_old_installation_access(client, monkeypatch):
    clock = freeze_datetime(
        monkeypatch, core_time, datetime(2026, 10, 14, 12, 0, 0, 123456, tzinfo=timezone.utc)
    )
    installed = upload(client)
    old = launched(client)
    assert "20261014T120000.123456Z" in old["applicationKey"]
    assert client.delete("/v1/plugins/installed/" + installed).status_code == 200
    clock.instant = clock.instant.replace(microsecond=123457)
    upload(client)
    new = launched(client)
    assert "20261014T120000.123457Z" in new["applicationKey"]
    assert new["applicationKey"] != old["applicationKey"]
    assert client.get(old["assetPath"]).status_code == 404
    assert client.post("/v1/workbench/applications/" + old["applicationKey"] + "/launch").status_code == 404
