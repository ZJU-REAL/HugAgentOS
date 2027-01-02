"""Workbench activity HTTP boundary, including unread projection without launch."""

import pytest
from tests.features.workbench.workbench_plugin_support import (
    act_as,
    import_package,
    package,
    plugin_items,
    plugin_resource,
    ui_of,
    use_own_sessions,
)


def install(client, db_session, declare):
    from api.routes.v1.plugins import router
    from core.foundation.db.models import UserShadow

    client.app.include_router(router)
    db_session.add(
        UserShadow(user_id="alice", username="Alice", extra_data={"can_import_plugin": True})
    )
    db_session.commit()
    assets = {"web/details.html": "<h1>Details</h1>"}
    import_package(client, package(mutate_manifest=lambda m: declare(ui_of(m)), assets=assets))
    item = plugin_items(client)[0]
    path = f"/v1/workbench/applications/{item['applicationKey']}/instances/hostinstance/activity"
    return path, item, {"revision": str(item["revision"]), **item["binding"]}


@pytest.fixture()
def plugin(client, db_session):
    def declare(ui):
        ui["applications"][0]["permissions"] = ["badge", "notification", "background"]
        ui["modules"][0]["grants"] = ["badge.update", "notification.show", "background"]

    path, item, binding = install(client, db_session, declare)
    assert client.post(path, json={"binding": binding}).status_code == 200
    return path, item, binding


def approve(client, path, capabilities):
    response = client.post(path + "/consent", json={"capabilities": capabilities})
    assert response.status_code == 200, response.text


def test_badge_needs_host_consent_is_bounded_and_survives_page_close(client, plugin):
    path, item, _ = plugin
    assert client.put(path + "/badge", json={"count": 3}).status_code == 403
    approve(client, path, ["badge"])
    for count in [1, 2, 3, 4, 5]:
        assert client.put(path + "/badge", json={"count": count}).status_code == 200
    assert client.put(path + "/badge", json={"count": 6}).status_code == 429
    assert client.put(path + "/badge", json={"count": True}).status_code == 422
    assert client.put(path + "/badge", json={"count": 10000}).status_code == 422
    assert client.delete(path).status_code == 200
    projection = client.get("/v1/workbench/me/activity").json()["data"]
    assert projection["badges"] == {item["applicationKey"]: {"count": 5}}
    assert projection["background"] == []
    assert client.put(path + "/badge", json={"count": 0}).status_code == 404


def test_notifications_plain_text_limited_and_dismissable(client, plugin):
    path, _, _ = plugin
    approve(client, path, ["notification"])
    response = client.post(path + "/notification", json={"title": "x", "body": "\u0000"})
    assert response.status_code == 422
    response = client.post(path + "/notification", json={"title": "x" * 81, "body": "x"})
    assert response.status_code == 422
    for index in range(3):
        response = client.post(path + "/notification", json={"title": "Update", "body": str(index)})
        assert response.status_code == 200
    response = client.post(path + "/notification", json={"title": "Update", "body": "4"})
    assert response.status_code == 429
    projection = client.get("/v1/workbench/me/activity").json()["data"]
    assert len(projection["notifications"]) == 3
    notification = projection["notifications"][0]
    response = client.delete("/v1/workbench/me/activity/notifications/" + notification["id"])
    assert response.status_code == 200
    assert len(client.get("/v1/workbench/me/activity").json()["data"]["notifications"]) == 2
    approve(client, path, [])
    assert client.get("/v1/workbench/me/activity").json()["data"]["notifications"] == []


def test_account_disable_revision_and_self_reported_gesture_do_not_grant(client, plugin):
    path, item, binding = plugin
    result = client.post(path + "/consent", json={"capabilities": ["badge"], "gesture": True})
    assert result.status_code == 422
    assert client.post(path, json={"binding": {**binding, "revision": "old"}}).status_code == 409
    approve(client, path, ["badge"])
    assert client.put(path + "/badge", json={"count": 4}).status_code == 200
    act_as(client, "bob", "Bob")
    assert client.put(path + "/badge", json={"count": 1}).status_code == 404
    assert client.get("/v1/workbench/me/activity").json()["data"]["badges"] == {}
    act_as(client, "alice", "Alice")
    response = client.patch(
        "/v1/plugins/installed/" + binding["installId"] + "/enable", json={"enabled": False}
    )
    assert response.status_code == 200, response.text
    assert client.get("/v1/workbench/me/activity").json()["data"]["badges"] == {}
    assert client.put(path + "/badge", json={"count": 1}).status_code == 404


def test_module_scope_cannot_be_forged(client, plugin):
    path, _, binding = plugin
    approve(client, path, ["badge", "notification"])
    assert client.put(path + "/badge", json={"count": 1, "moduleId": "another"}).status_code == 409
    response = client.post(
        path + "/notification", json={"title": "x", "body": "y", "moduleId": "another"}
    )
    assert response.status_code == 409
    assert client.post(path, json={"binding": binding, "moduleId": "another"}).status_code == 403


def test_concurrent_badge_storm_has_a_durable_shared_budget(
    client, plugin, db_session, monkeypatch
):
    from concurrent.futures import ThreadPoolExecutor

    path, _, _ = plugin
    approve(client, path, ["badge"])
    use_own_sessions(client, db_session, monkeypatch)

    def publish(index):
        return client.put(path + "/badge", json={"count": index + 1}).status_code

    with ThreadPoolExecutor(max_workers=6) as pool:
        statuses = list(pool.map(publish, range(10)))
    assert statuses.count(200) == 5
    assert statuses.count(429) == 5


def test_dismissal_does_not_reset_user_notification_budget(client, plugin):
    path, item, binding = plugin
    approve(client, path, ["notification"])
    for index in range(10):
        current = path.replace("hostinstance", "instance" + str(index % 4))
        assert client.post(current, json={"binding": binding}).status_code == 200
        response = client.post(current + "/notification", json={"title": "x", "body": "x"})
        assert response.status_code == 200
        nid = response.json()["data"]["id"]
        assert client.delete("/v1/workbench/me/activity/notifications/" + nid).status_code == 200
    current = path.replace("hostinstance", "lastinstance")
    assert client.post(current, json={"binding": binding}).status_code == 200
    assert (
        client.post(current + "/notification", json={"title": "x", "body": "x"}).status_code == 429
    )


def test_subpage_background_uses_owned_server_module_and_rejects_forgery(
    client, db_session, monkeypatch
):
    from core.capabilities.plugin_resources.crypto import encrypt_secret
    from core.foundation.db.models.plugin_resource import PluginResource

    monkeypatch.setenv("PLUGIN_RESOURCE_SECRET_KEY", "isolated-subpage-test-key")

    def declare(ui):
        ui["applications"][0]["permissions"] = ["background"]
        details = {"id": "details", "title": "Details"}
        ui["applications"][0]["views"] = [{**details, "path": "details", "moduleId": "details"}]
        entry = {"surface": "workspace", "entry": "web/details.html", "grants": ["background"]}
        ui["modules"].append({**details, **entry})

    path, item, binding = install(client, db_session, declare)
    forged = {**binding, "origin": {**binding["origin"], "id": "forged-origin"}}
    for body, status in [(binding, 200), (forged, 409)]:
        response = client.post(path, json={"binding": body, "moduleId": "details"})
        assert response.status_code == status, response.text
    for rid, module_id in [("details-resource", "details"), ("main-resource", "page")]:
        db_session.add(plugin_resource(rid, "alice", item, "hostinstance", module_id=module_id))
    db_session.commit()

    def background(resource_id, **extra):
        return client.post(path + "/background", json={"resourceId": resource_id, **extra})

    # Registration does not grant background execution.
    assert background("details-resource").status_code == 403
    approve(client, path, ["background"])
    assert background("unopened").status_code == 404
    # Module identity is server-owned, never taken from the request.
    assert background("main-resource", moduleId="details").status_code == 422
    mismatch = background("main-resource")
    assert mismatch.status_code == 403
    assert mismatch.json()["detail"]["code"] == "resource_module_mismatch"
    act_as(client, "other-owner", "Other owner")
    assert background("details-resource").status_code == 404
    act_as(client, "alice", "Alice")

    # Durable metadata alone cannot authorize a real background process.
    rejected = background("details-resource")
    assert rejected.status_code == 410
    assert rejected.json()["detail"] == "resource_credentials_expired"
    # Even a decryptable record cannot replace a physical deadline contract.
    db_session.get(PluginResource, "details-resource").descriptor = encrypt_secret("{}")
    db_session.commit()
    unsupported = background("details-resource")
    assert unsupported.status_code == 403
    assert unsupported.json()["detail"]["code"] == "unsupported_capability"
    assert client.get("/v1/workbench/me/activity").json()["data"]["background"] == []
