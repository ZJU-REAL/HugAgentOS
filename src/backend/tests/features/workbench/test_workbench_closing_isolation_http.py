"""Resource reconciliation must isolate cleanup retries from authoritative app revocation.

Resources are persisted fixtures; provider shutdown is fault injected. This is
authorization/lifecycle boundary evidence, not real OS-worker acceptance.
"""

import asyncio
import time

from fastapi.testclient import TestClient
from features.workbench import activity
from features.workbench.revocation_sweep import reconcile_owner
from core.foundation.db.engine import SessionLocal
from core.foundation.db.models import ContentBlock
from core.foundation.db.models.plugin_resource import PluginResource
from core.capabilities.plugin_resources.workers import service
from core.capabilities.plugin_resources import store
from tests.features.workbench.test_workbench_revocation_failure_http import USER, boundary, setup_workers  # noqa: F401

INSTANCE_A = "closing-instance-0001"
INSTANCE_B = "healthy-instance-0002"


def test_failed_closing_resource_does_not_revoke_healthy_sibling(boundary, monkeypatch):
    client, _ = boundary
    instances = {"cleanup-a": INSTANCE_A, "healthy-b": INSTANCE_B}
    item, prefix, tickets = setup_workers(client, instances, "healthy-b")
    calls = []
    fail = [True]

    async def shutdown(row, path, body=None, **kwargs):
        assert path == "/shutdown"
        calls.append(row.resource_id)
        if row.resource_id == "cleanup-a" and fail[0]:
            raise RuntimeError("isolated shutdown fault")
        return {"closed": True}

    monkeypatch.setattr(service, "request", shutdown)
    # A normal close fails. Its own access is ended, but application permission is valid.
    closer = TestClient(client.app, raise_server_exceptions=False)
    closer.cookies.update(client.cookies)
    try:
        response = closer.delete(
            prefix + "/instances/" + INSTANCE_A + "/resources/cleanup-a",
            headers={"Content-Type": "application/json"},
        )
        assert response.status_code == 500
    finally:
        closer.close()
    with SessionLocal() as db:
        assert db.get(PluginResource, "cleanup-a").status == "closing"
    # Reading the directory must leave cleanup to the resource reconciler.
    assert client.get("/v1/workbench/catalog/events").status_code == 200
    assert calls == ["cleanup-a"]
    asyncio.run(reconcile_owner(USER))
    assert calls == ["cleanup-a", "cleanup-a"]
    with SessionLocal() as db:
        value = activity.read(db, USER)
        assert item["applicationKey"] in value["grants"]
        assert INSTANCE_B in value["instances"]
        assert value["background"]["healthy-b"]["expiresAt"] > time.time()
        assert db.get(PluginResource, "healthy-b").status == "active"
        assert store.consume(db, tickets["healthy-b"][0], "healthy-b", "https://host.test") is not None
        for row in db.query(ContentBlock).all():
            if row.id.startswith("workbench_plugin_lease:"):
                assert row.payload["closed"] is False
    renew = client.put(
        prefix + "/revision-leases", json={"revision": item["revision"], "instanceId": INSTANCE_B}
    )
    assert renew.status_code == 200, renew.text
    alive = client.post(prefix + "/instances/" + INSTANCE_B + "/resources/healthy-b/lease", json={})
    assert alive.status_code == 200, alive.text
    assert client.get(prefix).status_code == 200

    fail[0] = False
    asyncio.run(reconcile_owner(USER))
    assert calls == ["cleanup-a", "cleanup-a", "cleanup-a"]
    with SessionLocal() as db:
        assert db.get(PluginResource, "cleanup-a").status == "closed"
        assert db.get(PluginResource, "healthy-b").status == "active"

    # Actual authorization loss still revokes every instance before cleanup.
    disabled = client.patch(
        "/v1/plugins/installed/" + item["binding"]["installId"] + "/enable", json={"enabled": False}
    )
    assert disabled.status_code == 200, disabled.text
    asyncio.run(reconcile_owner(USER))
    with SessionLocal() as db:
        value = activity.read(db, USER)
        assert value["grants"] == {}
        assert value["instances"] == {}
        assert db.get(PluginResource, "healthy-b").status == "closed"
        for row in db.query(ContentBlock).all():
            if row.id.startswith("workbench_plugin_lease:"):
                assert row.payload["closed"] is True
