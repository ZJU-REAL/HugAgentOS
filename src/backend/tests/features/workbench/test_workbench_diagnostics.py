"""WB19 authenticated diagnostic HTTP seams, using isolated persistence."""

import pytest
from core.foundation.db.engine import get_db
from core.foundation.db.models import UserShadow
from tests.db_support import memory_engine, share_session
from tests.features.workbench.workbench_plugin_support import act_as

ADMIN = {"Authorization": "Bearer wb19-config"}


@pytest.fixture()
def client(db_session, monkeypatch):
    from features.workbench.api.workbench import router
    from tests.http_support import make_api_client, make_user

    monkeypatch.setenv("CONFIG_TOKEN", "wb19-config")
    db_session.add(UserShadow(user_id="wb19-reader", username="Reader", extra_data={}))
    db_session.commit()
    return make_api_client(
        router, db_session=db_session, user=make_user("wb19-reader", "Reader"), monkeypatch=monkeypatch
    )


def test_failed_launch_has_private_diagnostic_and_admin_query(client):
    path = "/v1/workbench"
    response = client.post(path + "/applications/external:absent/launch", json={})
    assert response.status_code == 404
    diagnostic = response.json()["detail"]["diagnosticId"]
    own = client.get(path + "/me/diagnostics/" + diagnostic)
    assert own.status_code == 200
    assert own.json()["data"]["code"] == "app_not_found"
    assert "url" not in own.text
    assert client.get(path + "/admin/diagnostics").status_code in (401, 403)
    admin = client.get(path + "/admin/diagnostics", headers=ADMIN)
    assert admin.status_code == 200
    assert diagnostic in admin.text
    act_as(client, "other")
    foreign = client.get(path + "/me/diagnostics/" + diagnostic + "?user_id=wb19-reader")
    assert foreign.status_code == 404
    assert client.get(path + "/me/diagnostics").json()["data"]["items"] == []


def add_external(client, identifier, url):
    declaration = {
        "schemaVersion": "1.0.0",
        "id": identifier,
        "title": identifier,
        "target": {"kind": "external", "mode": "browser", "url": url},
    }
    response = client.post(
        "/v1/workbench/admin/external-applications",
        headers=ADMIN,
        json={"declaration": declaration, "enabled": True},
    )
    assert response.status_code == 200, response.text
    return declaration


def probe(client, identifier):
    return client.post(
        "/v1/workbench/admin/diagnostics/probe/external:" + identifier, headers=ADMIN, json={}
    )


@pytest.mark.parametrize("url", ["http://127.0.0.1/", "https://127.0.0.1/"])
def test_probe_rejects_private_ip_without_connecting(client, url):
    add_external(client, "wb19_private", url)
    response = probe(client, "wb19_private")
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "probe_target_denied"


def test_launch_outcomes_survive_a_failing_diagnostic_writer(client, monkeypatch):
    from features.workbench import diagnostics

    def unavailable(*args, **kwargs):
        raise RuntimeError("diagnostic-storage-fault-with-private-detail")

    key = "external:wb19_target"
    declaration = add_external(client, "wb19_target", "https://reports.example.org/")
    monkeypatch.setattr(diagnostics, "record", unavailable)

    def launch(status, code=None, **headers):
        path = "/v1/workbench/applications/" + key + "/launch"
        result = client.post(path, headers=headers, json={})
        assert result.status_code == status, result.text
        assert code is None or result.json()["detail"]["code"] == code
        assert result.headers["cache-control"] == "no-store"
        assert "diagnosticId" not in result.text and "private-detail" not in result.text

    launch(200)
    cross_site = {"Origin": "https://untrusted.example.org", "Sec-Fetch-Site": "cross-site"}
    launch(403, "invalid_origin", **cross_site)
    disabled = client.put(
        "/v1/workbench/admin/external-applications/" + key,
        headers=ADMIN,
        json={"declaration": declaration, "enabled": False, "revision": 1},
    )
    assert disabled.status_code == 200, disabled.text
    launch(409, "app_disabled")


def test_admin_checks_real_user_and_missing_user_is_not_invented(client):
    response = client.get("/v1/workbench/admin/diagnostics?user_id=wb19-reader", headers=ADMIN)
    assert response.status_code == 200
    chat = next(
        item
        for item in response.json()["data"]["applications"]
        if item["applicationKey"] == "builtin:chat"
    )
    assert chat["permissionStatus"] == "authorized"
    result = client.get("/v1/workbench/admin/diagnostics?user_id=missing", headers=ADMIN)
    assert result.status_code == 404


def test_browser_failure_reports_are_validated_without_secrets(client):
    result = client.post(
        "/v1/workbench/applications/builtin:chat/diagnostics",
        json={"code": "page_failed", "token": "never-log"},
    )
    assert result.status_code == 422
    assert "never-log" not in result.text
    result = client.post(
        "/v1/workbench/applications/builtin:chat/diagnostics", json={"code": "page_failed"}
    )
    assert result.status_code == 200
    assert result.json()["data"]["appKey"] == "builtin:chat"
    assert result.json()["data"]["installId"] is None
    assert result.json()["data"]["instanceId"] is None


def network(monkeypatch, addresses, peer="93.184.216.34", status=200):
    """External socket/TLS test double; not evidence of native network success."""
    import io
    import socket
    import ssl
    from types import SimpleNamespace
    from features.workbench import diagnostic_probe

    connected = []
    reply = f"HTTP/1.1 {status} status\r\nLocation: https://127.0.0.1/\r\nContent-Length: 0\r\n\r\n"

    class Wire:
        def settimeout(self, timeout):
            assert timeout <= 2

        def connect(self, address):
            connected.append(address)

        def getpeername(self):
            return (peer, 443)

        def sendall(self, value):
            assert value.startswith(b"HEAD ")
            assert b"Authorization" not in value and b"Cookie" not in value

        def makefile(self, *args, **kwargs):
            return io.BytesIO(reply.encode())

        def close(self):
            pass

    monkeypatch.setattr(
        diagnostic_probe,
        "socket",
        SimpleNamespace(
            SOCK_STREAM=socket.SOCK_STREAM,
            socket=lambda *_: Wire(),
            getaddrinfo=lambda *_: [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)) for ip in addresses
            ],
        ),
    )
    monkeypatch.setattr(
        diagnostic_probe,
        "ssl",
        SimpleNamespace(
            SSLError=socket.error,
            create_default_context=lambda: SimpleNamespace(
                verify_mode=ssl.CERT_REQUIRED, check_hostname=True,
                wrap_socket=lambda sock, server_hostname: sock
            ),
        ),
    )
    return connected


@pytest.mark.parametrize(
    "addresses,options,connections",
    [
        (["93.184.216.34", "127.0.0.1"], {}, 0),  # mixed public and private DNS answers
        (["93.184.216.34"], {"peer": "127.0.0.1"}, 1),
        (["93.184.216.34"], {"status": 302}, 1),  # the redirect is not followed
    ],
)
def test_probe_rejects_private_resolution_peer_and_redirect(
    client, monkeypatch, addresses, options, connections
):
    add_external(client, "wb19_target", "https://reports.example.org/")
    connected = network(monkeypatch, addresses, **options)
    response = probe(client, "wb19_target")
    assert response.status_code == 422
    assert connected == [("93.184.216.34", 443)] * connections
    assert "127.0.0.1" not in response.text


def test_self_resource_observation_distinguishes_registration_from_process_count(client, monkeypatch):
    # Explicitly model unavailable schema independently of collection order or SQL dialect.
    from sqlalchemy.orm import Session
    empty = memory_engine(tables=[])
    original = client.app.dependency_overrides[get_db]
    try:
        with Session(empty) as db:
            client.app.dependency_overrides[get_db] = lambda: db
            share_session(monkeypatch, db)
            response = client.get("/v1/workbench/me/diagnostics/resource-metrics?user_id=other")
            assert response.status_code == 200
            assert response.headers["cache-control"] == "private, no-store"
            value = response.json()["data"]
            assert value["registration"]["available"] is False
            assert value["runtime"]["complete"] is False
            assert value["runtime"]["appOwnerRunningWorkers"] is None
    finally:
        client.app.dependency_overrides[get_db] = original
        empty.dispose()
