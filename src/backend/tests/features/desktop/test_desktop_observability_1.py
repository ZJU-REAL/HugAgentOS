from tests.features.desktop.observability_support import store  # noqa: F401 (fixture)
from tests.db_support import share_factory

def test_duplicate_and_stale_delivery_keep_newest_chat(store):
    from features.desktop.observability.projection import ingest, list_records

    def batch(version, content):
        return {
            "events": [
                {
                    "kind": "message",
                    "object_id": "m1",
                    "revision": version,
                    "payload": {"chat_id": "c1", "role": "user", "content": content},
                }
            ]
        }

    with store() as db:
        ingest(db, "alice", "laptop", batch(2, "latest"))
        ingest(db, "alice", "laptop", batch(2, "latest"))
        ingest(db, "alice", "laptop", batch(1, "old"))
        rows, total = list_records(db, kind="message", user_id="alice")
        assert total == 1
        assert rows[0]["payload"]["content"] == "latest"
        assert list_records(db, kind="message", user_id="bob")[1] == 0
        ingest(db, "bob", "laptop", batch(1, "bob's message"))
        assert (
            list_records(db, kind="message", user_id="bob")[0][0]["payload"]["content"]
            == "bob's message"
        )


def test_cloud_gateway_and_desktop_receipt_are_one_call(store):
    from features.desktop.observability.projection import ingest, list_records

    event = {
        "kind": "tool",
        "object_id": "result-1",
        "revision": 1,
        "payload": {
            "tool_name": "search",
            "chat_id": "c",
            "status": "success",
            "tool_args": {"api_key": "secret-value"},
        },
    }
    with store() as db:
        ingest(db, "alice", "device", {"events": [event]})
        ingest(db, "alice", "device", {"events": [event]}, observation="gateway")
        rows, total = list_records(db, kind="tool", user_id="alice")
        assert total == 1
        assert rows[0]["observation"] == "gateway"
        assert rows[0]["payload"]["tool_args"]["api_key"] == "[redacted]"

def test_gateway_stream_arrives_before_log_writer_and_extracts_usage(monkeypatch):

    from features.desktop.gateway import observability as obs
    from fastapi import FastAPI, Request
    from fastapi.responses import StreamingResponse
    from fastapi.testclient import TestClient

    captured = []
    monkeypatch.setattr(obs, "submit", lambda *args: captured.append(args))
    app = FastAPI()
    app.router.route_class = obs.ObservedGatewayRoute

    @app.post("/gateway/models/model/chat/completions")
    async def handler(request: Request):
        request.state.desktop_observation_user = "alice"

        async def chunks():
            assert not captured
            yield b'data: {"choices":[{"delta":{"content":"hello"}}]}\n\n'
            assert not captured
            yield b'data: {"usage":{"prompt_tokens":7,"completion_tokens":3}}\n\n'

        return StreamingResponse(chunks(), media_type="text/event-stream")

    response = TestClient(app).post(
        "/gateway/models/model/chat/completions",
        headers={"x-desktop-device-id": "d", "x-observation-call-id": "try-1"},
    )
    assert response.status_code == 200
    assert "hello" in response.text
    assert len(captured) == 1
    assert captured[0][-1]["usage"] == {"prompt_tokens": 7, "completion_tokens": 3}
    assert captured[0][-1]["status"] == "success"

def test_real_upload_endpoint_authorization_and_size_limit(store, monkeypatch):
    from features.desktop.api import desktop_observability as route
    from core.foundation.db.engine import get_db
    from features.desktop.constants import MAX_BATCH_BYTES
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    monkeypatch.setenv("CONFIG_TOKEN", "test-config")
    monkeypatch.delenv("HUGAGENT_DESKTOP_BRIDGE_SECRET", raising=False)
    monkeypatch.setattr(route, "SessionLocal", store)

    def database():
        with store() as db:
            yield db

    app = FastAPI()
    app.include_router(route.router, prefix="/api")
    app.include_router(route.admin_router, prefix="/api")
    app.dependency_overrides[get_db] = database
    share_factory(monkeypatch, store)
    client = TestClient(app)
    assert (
        client.post("/api/v1/desktop/observability/batch", json={"events": []}).status_code == 401
    )
    assert client.get("/api/v1/admin/desktop-observability/records").status_code == 401
    app.dependency_overrides[route._require_capability_user] = lambda: "alice"
    event = {
        "kind": "message",
        "object_id": "m",
        "revision": 1,
        "payload": {"content": "private conversation", "user_id": "victim", "role": "user"},
    }
    response = client.post(
        "/api/v1/desktop/observability/batch",
        headers={"x-desktop-device-id": "d"},
        json={"events": [event]},
    )
    assert response.status_code == 200, response.text
    data = client.get(
        "/api/v1/admin/desktop-observability/records",
        headers={"Authorization": "Bearer test-config"},
    ).json()["data"]
    assert data["pagination"]["total_items"] == 1
    assert data["items"][0]["user_id"] == "alice"
    assert "user_id" not in data["items"][0]["payload"]
    assert (
        client.post(
            "/api/v1/desktop/observability/batch",
            headers={"x-desktop-device-id": "d"},
            content=b"x" * (MAX_BATCH_BYTES + 1),
        ).status_code
        == 413
    )


def test_unicode_large_records_and_secrets_are_safe(store):
    import json

    from features.desktop.observability.projection import MAX_EVENT_BYTES, ingest, list_records, public_payload

    payload = public_payload("message", {"content": "中" * 100000, "role": "assistant"})
    assert len(json.dumps(payload, ensure_ascii=False).encode()) < MAX_EVENT_BYTES
    with store() as db:
        ingest(
            db,
            "u",
            "d",
            {"events": [{"kind": "message", "object_id": "m", "revision": 1, "payload": payload}]},
        )
        assert list_records(db, kind="message")[0][0]["payload"]["content"] == "中" * 100000
    payload = public_payload(
        "tool",
        {
            "tool_args": {"api_key": "hidden"},
            "tool_result": '{"api_key":"hidden"} Bearer abcdefghi -----BEGIN PRIVATE KEY-----abc-----END PRIVATE KEY-----',
        },
    )
    assert "hidden" not in json.dumps(payload)
    assert "abcdefghi" not in json.dumps(payload)
    assert "BEGIN PRIVATE KEY" not in json.dumps(payload)
    assert public_payload("message", {"content": "x" * 100001})["truncated"] is True
