from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from features.desktop.api import desktop_capability_state
from features.desktop.capability import models, security, service


@pytest.fixture(autouse=True)
def _fake_connection_secrets(monkeypatch):
    monkeypatch.setattr(security, "_known_cloud_secrets", lambda uid, **_: set())
    monkeypatch.setattr(
        security, "_model_credentials_and_public_identifiers", lambda **_: (set(), set())
    )


def _event_stream(chunk: bytes) -> httpx.AsyncByteStream:
    class EventStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield chunk

    return EventStream()


def _provider(provider_type: str, provider: str, api_protocol, **extra):
    return SimpleNamespace(
        provider_type=provider_type,
        provider=provider,
        extra_config={"api_protocol": api_protocol} if api_protocol else {},
        **extra,
    )


class _StubSession:
    """A session whose provider lookup returns exactly one prepared row."""

    def __init__(self, provider):
        self._provider = provider

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def query(self, *_models):
        return self

    def filter(self, *_conditions):
        return self

    def first(self):
        return self._provider


def test_model_gateway_replaces_model_and_credentials(monkeypatch, capability_client):
    captured: dict = {}

    def resolve_target(user_id: str, provider_id: str):
        assert user_id == "user-1"
        assert provider_id == "provider-1"
        return {
            "url": "http://192.0.2.10:1029/v1/chat/completions",
            "api_key": "real-cloud-key",
            "model_name": "deepseek-private",
            "provider_type": "chat",
            "path": "chat/completions",
        }

    async def upstream(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        captured["json"] = json.loads(request.content)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream", "x-secret-upstream": "drop-me"},
            stream=_event_stream(b'data: {"choices":[]}\n\n'),
        )

    monkeypatch.setattr(service, "resolve_model_gateway_target", resolve_target)
    gateway_client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    monkeypatch.setattr(desktop_capability_state, "gateway_client", gateway_client)

    with capability_client("user-1") as client:
        response = client.post(
            "/v1/desktop/capability/gateway/models/provider-1/chat/completions",
            headers={
                "authorization": "Bearer desktop-capability-token",
                "x-api-key": "forged-key",
                "cookie": "forged=1",
            },
            json={"model": "attacker-selected-model", "messages": [], "stream": True},
        )

    asyncio.run(gateway_client.aclose())
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert "x-secret-upstream" not in response.headers
    assert captured["url"] == "http://192.0.2.10:1029/v1/chat/completions"
    assert captured["headers"]["authorization"] == "Bearer real-cloud-key"
    assert "x-api-key" not in captured["headers"]
    assert "cookie" not in captured["headers"]
    assert captured["json"]["model"] == "deepseek-private"


def test_model_gateway_rejects_wrong_protocol_path(monkeypatch, capability_client):
    monkeypatch.setattr(
        service,
        "resolve_model_gateway_target",
        lambda _user_id, _provider_id: {
            "url": "https://models.example/v1/chat/completions",
            "api_key": "real-key",
            "model_name": "chat-model",
            "provider_type": "chat",
            "path": "chat/completions",
        },
    )
    with capability_client("user-1") as client:
        response = client.post(
            "/v1/desktop/capability/gateway/models/provider-1/embeddings",
            json={"model": "chat-model", "input": "secret"},
        )
    assert response.status_code == 404


def test_manifest_endpoint_supports_revision_revalidation(monkeypatch, capability_client):
    manifest = {"version": 2, "revision": "a" * 64, "servers": []}
    monkeypatch.setattr(service, "build_user_capability_manifest", lambda _uid, **_kwargs: manifest)

    with capability_client("user-1") as client:
        first = client.get("/v1/desktop/capability/manifest")
        unchanged = client.get(
            "/v1/desktop/capability/manifest",
            headers={"if-none-match": '"' + "a" * 64 + '"'},
        )

    assert first.status_code == 200
    assert first.headers["etag"] == '"' + "a" * 64 + '"'
    assert unchanged.status_code == 304


def test_mcp_json_call_gateway_uses_schema_revision_and_safe_context(monkeypatch, capability_client):
    captured: dict = {}

    def resolve(user_id, server_id, tool_name, *, schema_hash):
        captured["schema_hash"] = schema_hash
        if (user_id, server_id, tool_name) != ("user-1", "server-1", "search"):
            return None
        return {
            "user_id": user_id,
            "server_id": server_id,
            "target": {"url": "https://mcp.example/mcp"},
            "tool": {
                "name": tool_name,
                "description": "Search",
                "inputSchema": {"type": "object", "properties": {}},
            },
        }

    async def invoke(resolved, arguments, runtime_headers):
        captured.update(resolved=resolved, arguments=arguments, runtime_headers=runtime_headers)
        return {
            "content": [{"type": "text", "text": "ok"}],
            "state": "running",
            "is_last": True,
            "metadata": {"origin": "cloud"},
            "id": "chunk-1",
        }

    monkeypatch.setattr(service, "resolve_gateway_tool", resolve)
    monkeypatch.setattr(service, "invoke_gateway_tool", invoke)

    with capability_client("user-1") as client:
        response = client.post(
            "/v1/desktop/capability/gateway/server-1/call",
            headers={
                "x-current-user-id": "forged-user",
                "x-chat-id": "chat-1",
                "x-reranker-enabled": "true",
                "x-api-key": "must-not-reach-upstream",
            },
            json={
                "tool_name": "search",
                "arguments": {"query": "hello"},
                "schema_hash": "a" * 64,
            },
        )

    assert response.status_code == 200
    assert captured["schema_hash"] == "a" * 64
    assert captured["arguments"] == {"query": "hello"}
    assert captured["runtime_headers"] == {
        "x-chat-id": "chat-1",
        "x-reranker-enabled": "true",
    }


def test_gateway_forwards_each_model_on_the_protocol_it_actually_speaks():
    """A Responses-protocol model must not be proxied to ``/chat/completions``."""
    resolve = models._upstream_model_path
    assert resolve(_provider("chat", "openai_compatible", "responses")) == "responses"
    assert resolve(_provider("chat", "deepseek", "responses")) == "responses"
    assert resolve(_provider("chat", "openai_compatible", "chat_completions")) == "chat/completions"
    assert resolve(_provider("chat", "zhipu", "chat_completions")) == "chat/completions"
    assert resolve(_provider("chat", "openai_compatible", None)) == "responses"
    assert resolve(_provider("embedding", "openai_compatible", None)) == "embeddings"
    assert resolve(_provider("reranker", "openai_compatible", None)) == "rerank"


def test_a_responses_model_reaches_the_gateway_instead_of_404(monkeypatch, capability_client):
    """The whole route, not just the path helper."""
    captured: dict = {}
    provider = _provider(
        "chat", "openai_compatible", "responses",
        provider_id="provider-1", model_name="deepseekv4-flash-vision",
        base_url="http://192.0.2.10:1029/v1", api_key="real-cloud-key", is_active=True,
    )

    async def upstream(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_event_stream(b'data: {"type":"response.completed"}\n\n'),
        )

    monkeypatch.setattr(models, "SessionLocal", lambda: _StubSession(provider))
    monkeypatch.setattr(models, "_model_provider_allowed", lambda *_a, **_k: True)
    # 出口脱敏集合与本用例无关；品牌分支在这里还会查凭据策略，测试环境没有。
    monkeypatch.setattr(service, "gateway_stream_secrets", lambda *_a, **_k: set())
    monkeypatch.setattr(
        desktop_capability_state, "gateway_client", httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    )

    with capability_client("user-1") as client:
        response = client.post(
            "/v1/desktop/capability/gateway/models/provider-1/responses",
            headers={"authorization": "Bearer desktop-capability-token"},
            json={"model": "whatever-the-client-said", "input": "hi"},
        )

    assert response.status_code == 200, "Responses 协议的模型不应再被网关判成 404"
    assert captured["url"] == "http://192.0.2.10:1029/v1/responses"


def test_a_chat_completions_model_still_rejects_a_responses_request(monkeypatch, capability_client):
    """The guard itself stays: a client may not pick the upstream path."""
    provider = _provider(
        "chat", "zhipu", "chat_completions",
        provider_id="provider-2", model_name="glm-5.3",
        base_url="http://192.0.2.11:1029/v1", api_key="k", is_active=True,
    )
    monkeypatch.setattr(models, "SessionLocal", lambda: _StubSession(provider))
    monkeypatch.setattr(models, "_model_provider_allowed", lambda *_a, **_k: True)

    with capability_client("user-1") as client:
        response = client.post(
            "/v1/desktop/capability/gateway/models/provider-2/responses",
            headers={"authorization": "Bearer desktop-capability-token"},
            json={"input": "hi"},
        )

    assert response.status_code == 404
