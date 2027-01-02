"""Workbench capability HTTP authorization boundaries."""

from tests.features.workbench.test_workbench_plugin_routes import client, launched
from tests.features.workbench.workbench_plugin_support import (
    act_as,
    import_package,
    package,
    ui_of,
    use_own_sessions,
)

HOST = {"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"}
INSTANCE = "capability_http_instance_123"


def install(client):
    """The launch, its capability endpoint and the identity every request repeats."""

    def _configure(manifest):
        ui = ui_of(manifest)
        ui["modules"][0]["grants"] = ["data.query", "file.save", "data_source:records"]
        ui["data_sources"] = [{"id": "records", "url": "https://records.example.org/rows"}]

    import_package(client, package(html="<h1>Capabilities</h1>", mutate_manifest=_configure))
    launch = launched(client)
    root = "/v1/workbench/applications/" + launch["applicationKey"]
    body = {"revision": launch["revision"], "instanceId": INSTANCE}
    lease = client.post(root + "/revision-leases", headers=HOST, json=body)
    assert lease.status_code == 200, lease.text
    return root + "/capabilities", body


def approve(client, endpoint, body, capabilities, headers=HOST, **extra):
    return client.post(
        endpoint + "/approval",
        json={**body, "capabilities": capabilities, **extra},
        headers=headers,
    )


def approved(client, capabilities):
    endpoint, body = install(client)
    result = approve(client, endpoint, body, capabilities)
    assert result.status_code == 200, result.text
    return endpoint, {**body, "approvalId": result.json()["data"]["approvalId"]}


def save(client, endpoint, data, name="wb09.txt", content=b"Real isolated content"):
    return client.post(
        endpoint + "/files/save",
        data=data,
        files={"file": (name, content, "text/plain")},
        headers=HOST,
    )


def test_opaque_origin_cannot_approve_or_self_grant(client):
    endpoint, body = install(client)
    opaque = {"Origin": "null", "Sec-Fetch-Site": "cross-site"}
    assert approve(client, endpoint, body, ["file.save"], opaque).status_code == 403
    assert approve(client, endpoint, body, ["file.save"], approve=True).status_code == 422


def test_approval_does_not_expand_and_revocation_blocks_file_writes(client):
    endpoint, data = approved(client, ["file.save"])
    body = {key: data[key] for key in ("revision", "instanceId")}
    # Supported by the host, but not requested by this package.
    expanded = approve(client, endpoint, body, ["file.pick"])
    assert expanded.status_code == 403
    assert expanded.json()["detail"]["code"] == "capability_not_requested"
    response = save(client, endpoint, data)
    assert response.status_code == 200, response.text
    assert response.json()["data"]["size"] == 21
    assert "storage" not in response.text and "approvalId" not in response.text
    revoked = client.delete(
        endpoint + "/approval/" + data["approvalId"], params=body, headers=HOST
    )
    assert revoked.status_code == 200
    assert save(client, endpoint, data).status_code == 403


def test_approval_exact_identity_version_and_source_boundary(client):
    endpoint, data = approved(client, ["data.query"])
    query = {**data, "sourceId": "private", "params": {}}

    def status(**changes):
        response = client.post(
            endpoint + "/data/query", json={**query, **changes}, headers=HOST
        )
        return response.status_code

    assert status() == 403
    assert status(revision="old") == 409
    act_as(client, "other")
    assert status() == 404


def test_server_rate_budget_cannot_be_reset_by_new_http_requests(client, monkeypatch):
    from features.workbench import capabilities

    # The budget is counted per clock minute: stay inside one.
    now = capabilities.utc_now()
    monkeypatch.setattr(capabilities, "utc_now", lambda: now)
    endpoint, data = approved(client, ["file.save"])
    for _ in range(30):
        response = save(client, endpoint, data, "../invalid")
        assert response.status_code == 422, response.text
    assert save(client, endpoint, data).status_code == 429


def check(client, endpoint, data, capability="file.save"):
    body = {**data, "capability": capability}
    return client.post(endpoint + "/check", json=body, headers=HOST).status_code


def test_per_operation_check_detects_policy_revocation(client, db_session):
    from core.foundation.db.models import UserShadow

    endpoint, data = approved(client, ["file.save"])
    assert check(client, endpoint, data) == 200
    assert check(client, endpoint, data, "navigation.open") == 403
    db_session.get(UserShadow, "wb07").extra_data = {"allowed_apps": []}
    db_session.commit()
    assert check(client, endpoint, data) == 404


def test_simultaneous_approvals_are_all_kept_and_distinct(client, db_session, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    endpoint, body = install(client)
    use_own_sessions(client, db_session, monkeypatch)
    with ThreadPoolExecutor(max_workers=4) as pool:
        grants = list(pool.map(lambda _: approve(client, endpoint, body, ["file.save"]), range(4)))
    tokens = {r.json()["data"]["approvalId"] for r in grants}
    assert len(tokens) == 4
    for token in tokens:
        assert check(client, endpoint, {**body, "approvalId": token}) == 200
