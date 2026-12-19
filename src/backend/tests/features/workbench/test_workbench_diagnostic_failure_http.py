"""Real router/session/database outcomes survive optional diagnostic writer failure."""

import asyncio

import pytest

from core.auth.session import create_session
from core.config.settings import settings
from core.db.models import UserShadow
from features.workbench import diagnostics
from features.workbench.api.workbench import router
from tests.http_support import make_api_client

BASE = "/v1/workbench"
KEY = "external:telemetry_failure"
DECLARATION = {
    "schemaVersion": "1.0.0",
    "id": "telemetry_failure",
    "title": "Telemetry failure",
    "target": {"kind": "external", "mode": "browser", "url": "https://reports.example.org/"},
}


@pytest.fixture()
def client(db_session, monkeypatch):
    assert settings.auth.mode == "session" and settings.session.store_type == "memory"
    monkeypatch.setenv("CONFIG_TOKEN", "diagnostic-failure-test-config")
    db_session.add(UserShadow(user_id="diagnostic-failure-user", username="Reader", extra_data={}))
    db_session.commit()
    token = asyncio.run(create_session({"user_id": "diagnostic-failure-user", "username": "Reader"}))
    with make_api_client(router, db_session=db_session, monkeypatch=monkeypatch) as browser:
        browser.cookies.set(settings.session.cookie_name, token)
        response = browser.post(
            BASE + "/admin/external-applications",
            headers={"Authorization": "Bearer diagnostic-failure-test-config"},
            json={"declaration": DECLARATION, "enabled": True},
        )
        assert response.status_code == 200, response.text

        def unavailable(*args, **kwargs):
            raise RuntimeError("diagnostic-storage-fault-with-private-detail")

        monkeypatch.setattr(diagnostics, "record", unavailable)
        yield browser


def _assert_private_no_leak(response):
    assert response.headers["cache-control"] == "no-store"
    assert "diagnosticId" not in response.text and "private-detail" not in response.text


def test_success_and_conditional_catalog_keep_original_outcomes(client):
    result = client.get(BASE + "/catalog")
    assert result.status_code == 200, result.text
    assert KEY in [item["applicationKey"] for item in result.json()["data"]["items"]]
    etag = result.headers["etag"]
    unchanged = client.get(BASE + "/catalog", headers={"If-None-Match": etag})
    assert unchanged.status_code == 304 and unchanged.content == b"" and unchanged.headers["etag"] == etag
    launch = client.post(BASE + "/applications/" + KEY + "/launch", json={})
    assert launch.status_code == 200, launch.text
    assert launch.json()["data"]["target"] == DECLARATION["target"]
    _assert_private_no_leak(launch)


def test_denied_origin_retains_403_without_invented_receipt(client):
    result = client.post(
        BASE + "/applications/" + KEY + "/launch",
        headers={"Origin": "https://untrusted.example.org", "Sec-Fetch-Site": "cross-site"},
        json={},
    )
    assert result.status_code == 403 and result.json()["detail"]["code"] == "invalid_origin"
    _assert_private_no_leak(result)


def test_disabled_application_retains_409_without_invented_receipt(client):
    updated = client.put(
        BASE + "/admin/external-applications/" + KEY,
        headers={"Authorization": "Bearer diagnostic-failure-test-config"},
        json={"declaration": DECLARATION, "enabled": False, "revision": 1},
    )
    assert updated.status_code == 200, updated.text
    result = client.post(BASE + "/applications/" + KEY + "/launch", json={})
    assert result.status_code == 409 and result.json()["detail"]["code"] == "app_disabled"
    _assert_private_no_leak(result)
