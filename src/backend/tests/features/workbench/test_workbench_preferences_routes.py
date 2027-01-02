"""Public navigation preference behavior through authenticated HTTP."""

import pytest
from tests.features.workbench.workbench_plugin_support import act_as, use_own_sessions

BASE = "/v1/workbench/me/navigation-preferences"


def test_navigation_is_independent_durable_conditional_and_keeps_unavailable_references(client):
    initial = client.get(BASE).json()["data"]
    assert initial == {"revision": 0, "pinned": None, "order": [], "environment": "web"}
    body = {
        "revision": 0,
        "pinned": ["builtin:projects", "external:temporarily_missing"],
        "order": ["external:temporarily_missing", "builtin:projects"],
    }
    saved = client.put(BASE, json=body)
    assert saved.status_code == 200, saved.text
    assert saved.json()["data"]["revision"] == 1
    assert client.put(BASE, json=body).status_code == 409
    assert client.get(BASE).json()["data"]["pinned"] == body["pinned"]


def test_user_environment_isolation_and_reset_do_not_change_other_preferences(client, db_session):
    from core.foundation.db.models import UserShadow

    own = {"theme": "dark", "preferences": {"language": "en"}}
    db_session.add(UserShadow(user_id="alice", username="Alice", extra_data=own))
    db_session.commit()
    body = {"revision": 0, "pinned": [], "order": ["plugin:install_123:missing"]}
    assert client.put(BASE + "?environment=local", json=body).status_code == 200
    assert client.get(BASE).json()["data"]["revision"] == 0
    act_as(client, "bob", "Bob")
    assert client.get(BASE + "?environment=local").json()["data"]["revision"] == 0
    response = client.put(
        BASE + "?environment=local", json={**body, "pinned": ["builtin:automation"]}
    )
    assert response.status_code == 200
    act_as(client, "alice", "Alice")
    assert client.get(BASE + "?environment=local").json()["data"]["pinned"] == []
    response = client.put(
        BASE + "?environment=local", json={"revision": 1, "pinned": None, "order": []}
    )
    assert response.status_code == 200
    assert client.get(BASE + "?environment=local").json()["data"]["pinned"] is None
    db_session.expire_all()
    assert db_session.get(UserShadow, "alice").extra_data == own


@pytest.mark.parametrize("revision", [0, 1])
def test_two_devices_same_revision_have_one_winner(client, db_session, revision, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    if revision:
        assert client.put(BASE, json={"revision": 0, "pinned": [], "order": []}).status_code == 200
    use_own_sessions(client, db_session, monkeypatch)
    barrier = Barrier(2)

    def write(key):
        barrier.wait()
        return client.put(
            BASE, json={"revision": revision, "pinned": [key], "order": []}
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(write, ["builtin:projects", "external:missing"])) == [200, 409]
    final = client.get(BASE).json()["data"]
    assert final["revision"] == revision + 1
    assert final["pinned"] in [["builtin:projects"], ["external:missing"]]


@pytest.mark.parametrize(
    "body",
    [
        {"revision": True, "pinned": [], "order": []},
        {"revision": 0, "pinned": ["https://evil.example"], "order": []},
        {"revision": 0, "pinned": ["builtin:projects", "builtin:projects"], "order": []},
        {"revision": 0, "pinned": [], "order": [], "user_id": "bob"},
        {"revision": 0, "pinned": [], "order": ["builtin:settings"] * 201},
    ],
)
def test_invalid_or_forged_preferences_are_rejected_without_echoing_values(client, body):
    result = client.put(BASE, json=body)
    assert result.status_code == 422
    assert "https://evil.example" not in result.text
    assert client.get(BASE).json()["data"]["revision"] == 0


def test_environment_and_json_boundaries_are_enforced(client):
    assert client.get(BASE + "?environment=arbitrary").status_code == 422
    assert client.put(BASE, content="{}", headers={"Content-Type": "text/plain"}).status_code == 415


def test_preferences_do_not_grant_discovery_or_mutate_admin_policy(client, db_session):
    from core.foundation.db.models import UserShadow

    db_session.add(UserShadow(user_id="alice", username="Alice", extra_data={"allowed_apps": []}))
    db_session.commit()
    response = client.put(BASE, json={"revision": 0, "pinned": ["external:secret"], "order": []})
    assert response.status_code == 200
    directory = client.get("/v1/workbench/catalog").json()["data"]
    assert not any(item["applicationKey"] == "external:secret" for item in directory["items"])
    assert directory["policy"]["revision"] == 0
    assert client.post("/v1/workbench/applications/external:secret/launch").status_code == 404
