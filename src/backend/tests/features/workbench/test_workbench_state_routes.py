"""Public application state HTTP contract."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from tests.features.workbench.workbench_plugin_support import act_as, use_own_sessions

BASE = "/v1/workbench/me/application-state/builtin:chat"
SCOPE = "?workspace=main&packageRevision=1"


def body(revision=0, **values):
    return {"revision": revision, "schemaVersion": "1", "payload": {"filter": "open"}, **values}


def test_state_durable_cas_and_scope_isolation(client):
    assert client.get(BASE + SCOPE).status_code == 200
    assert client.get(BASE + SCOPE).json()["data"]["revision"] == 0
    assert client.put(BASE + SCOPE, json=body()).status_code == 200
    assert client.put(BASE + SCOPE, json=body()).status_code == 409
    assert client.get(BASE + SCOPE).json()["data"]["payload"] == {"filter": "open"}
    assert client.get(BASE + "?workspace=other&packageRevision=1").json()["data"]["revision"] == 0
    assert client.get(BASE + "?packageRevision=old").status_code == 409
    act_as(client, "bob", "Bob")
    assert client.get(BASE + SCOPE).json()["data"]["revision"] == 0


def test_schema_change_requires_explicit_reset(client):
    assert client.put(BASE + SCOPE, json=body()).status_code == 200
    result = client.get(BASE + SCOPE + "&schemaVersion=2").json()["data"]
    assert result["resetRequired"] is True and result["payload"] is None and result["revision"] == 1
    assert client.put(BASE + SCOPE, json=body(1, schemaVersion="2")).status_code == 409
    assert client.put(BASE + SCOPE, json=body(1, schemaVersion="2", reset=True)).status_code == 200


@pytest.mark.parametrize(
    "payload",
    [
        {"access_token": "secret"},
        {"nested": [{"password": "secret"}]},
        {"url": "https://example.com/?token=secret"},
        {"x": "Bearer abc"},
        {"x": "a" * (256 * 1024)},
    ],
)
def test_credentials_and_oversize_never_persist_or_echo(client, payload):
    result = client.put(BASE + SCOPE, json=body(payload=payload))
    assert result.status_code in [413, 422]
    assert "secret" not in result.text
    assert client.get(BASE + SCOPE).json()["data"]["revision"] == 0


def test_json_identity_and_hidden_boundaries(client, db_session):
    from core.foundation.db.models import ContentBlock

    assert client.put(BASE + SCOPE, json=body(user_id="bob")).status_code == 422
    response = client.put(BASE + SCOPE, content="{}", headers={"Content-Type": "text/plain"})
    assert response.status_code == 415
    response = client.get("/v1/workbench/me/application-state/external:missing?packageRevision=1")
    assert response.status_code == 404
    db_session.add(
        ContentBlock(
            id="workbench_policy",
            payload={"revision": 1, "defaultPinned": [], "forced": [], "hidden": ["builtin:chat"]},
        )
    )
    db_session.commit()
    assert client.get(BASE + SCOPE).status_code == 404
    assert client.put(BASE + SCOPE, json=body()).status_code == 404


@pytest.mark.parametrize("quota", ["USER", "APP"])
def test_quotas_count_all_workspaces(client, monkeypatch, quota):
    monkeypatch.setenv(f"WORKBENCH_STATE_{quota}_BYTES", "256")
    assert client.put(BASE + SCOPE, json=body(payload={"filter": "a" * 180})).status_code == 200
    other = BASE + "?workspace=two&packageRevision=1"
    assert client.put(other, json=body(payload={"filter": "b" * 180})).status_code == 413
    assert client.get(BASE + SCOPE).json()["data"]["payload"] == {"filter": "a" * 180}


def test_concurrent_state_creation_has_one_cas_winner(client, db_session, monkeypatch):
    use_own_sessions(client, db_session, monkeypatch)
    barrier = Barrier(2)

    def write(value):
        barrier.wait()
        return client.put(BASE + SCOPE, json=body(payload={"filter": value})).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(write, ["first", "second"])) == [200, 409]
    assert client.get(BASE + SCOPE).json()["data"]["revision"] == 1
