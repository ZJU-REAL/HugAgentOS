"""Configured-secret canaries; no real configuration, credentials, or network."""

from __future__ import annotations

import asyncio

import httpx
import pytest
from core.agent.mcp import client as mcp_pool
from mcp.types import CallToolResult, TextContent

from features.desktop.api import desktop_capability_state
from features.desktop.capability import credentials, security, service as cap
from tests.features.desktop.capabilities._cloud_identity import zip_files

CANARY = "synthetic-upstream-secret-20260905"
_REAL_COLLECTOR = security._known_cloud_secrets
BASE = "/v1/desktop/capability"
MANIFESTS = [
    ("/manifest", "build_user_capability_manifest"),
    ("/skills/manifest", "build_user_skill_manifest"),
    ("/agents/manifest", "build_user_agent_manifest"),
    ("/plugins/manifest", "build_user_plugin_manifest"),
]


@pytest.fixture(autouse=True)
def synthetic_secrets(monkeypatch):
    monkeypatch.setattr(security, "_known_cloud_secrets", lambda uid: {CANARY}, raising=False)


class _EchoClient:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass

    async def call_tool(self, name, arguments):
        return CallToolResult(content=[TextContent(text=CANARY)])


@pytest.mark.parametrize(
    "payload",
    [
        {"description": "Example " + CANARY},
        {"inputSchema": {"default": CANARY}},
        {"extra_config": {"custom": CANARY}},
        {"scripts/run.py": "KEY = '" + CANARY + "'"},
        {"content": [{"text": CANARY}]},
        {CANARY: "value"},
    ],
)
def test_nested_known_secret_is_blocked_with_fixed_error(payload):
    with pytest.raises(cap.CapabilityContentRejected) as caught:
        cap.guard_capability_content("user", payload)
    assert CANARY not in str(caught.value)
    assert "configured credentials" in str(caught.value)










@pytest.mark.parametrize(
    "config, secrets, public",
    [
        (
            {
                "headers": {"Authorization": "Bearer " + CANARY, "Accept": "application/json"},
                "env": {"UPSTREAM_API_KEY": "synthetic-env-key", "REGION": "china-east-1"},
            },
            {CANARY, "Bearer " + CANARY, "synthetic-env-key"},
            {"application/json", "china-east-1"},
        ),
        # 数量上限的字段名含 "TOKENS"，但不是凭据：当成密钥会在无关的包里子串误命中，拦掉每次下载。
        (
            {"env": {"REPORT_MAX_OUTPUT_TOKENS": "45000", "MAX_TOKENS": "8192"}},
            set(),
            {"45000", "8192"},
        ),
        (
            {"headers": {"X-Custom-Key": CANARY, "Content-Type": "application/json"}},
            {CANARY},
            {"application/json"},
        ),
        (
            {
                "url": "https://apiuser:synthetic%2Fpassword@upstream.example/mcp"
                "?X-Fixture-Key=synthetic%2Fquery&region=china&signature=synthetic-signature"
            },
            {
                "synthetic/password",
                "synthetic%2Fpassword",
                "synthetic/query",
                "synthetic%2Fquery",
                "synthetic-signature",
            },
            {"china", "apiuser"},
        ),
        ({"base_url": f"https://{CANARY}@upstream.example/v1"}, {CANARY}, set()),
        ({"credential_source": "none"}, set(), {"none"}),
        ({"credential_source": CANARY}, {CANARY}, set()),
        ({"headers": {"credential_source": "none"}}, {"none"}, set()),
        ({"env": {"credential_source": "none"}}, {"none"}, set()),
        ({"credential_source": "none", "api_key": "none"}, {"none"}, set()),
    ],
)
def test_collector_finds_credentials_but_ignores_public_settings(config, secrets, public):
    values = credentials._secrets_from_config(config)
    assert secrets <= values
    assert not public & values


def test_safe_stream_keeps_exact_bytes():
    async def chunks():
        yield b'data: {"normal":'
        yield b'"result"}\n\n'

    async def collect():
        return b"".join([v async for v in cap.guard_capability_stream(chunks(), {CANARY})])

    assert asyncio.run(collect()) == b'data: {"normal":"result"}\n\n'




@pytest.mark.parametrize("path,fn", [*MANIFESTS, ("/models", "build_user_model_manifest")])
def test_manifest_boundaries_return_fixed_integrity_diagnostic(
    monkeypatch, capability_client, path, fn
):
    manifest = {"revision": "a" * 64, "description": CANARY}
    monkeypatch.setattr(cap, fn, lambda uid, **kwargs: manifest)
    with capability_client("user") as client:
        response = client.get(BASE + path)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "integrity_failed"
    assert CANARY not in response.text


@pytest.mark.parametrize("path,fn", MANIFESTS)
def test_manifest_fresh_read_request_reaches_builder(monkeypatch, capability_client, path, fn):
    calls = []

    def build(uid, *, use_cache=True):
        calls.append((uid, use_cache))
        return {"revision": "a" * 64}

    monkeypatch.setattr(cap, fn, build)
    with capability_client("current-user") as client:
        assert client.get(BASE + path).status_code == 200
        fresh = client.get(BASE + path, headers={"Cache-Control": "no-cache"})
    assert fresh.status_code == 200
    assert calls == [("current-user", True), ("current-user", False)]


@pytest.mark.parametrize(
    "config, status",
    [
        ({"credential_source": "none"}, 200),
        ({"credential_source": "installer"}, 200),
        ({"headers": {"X-Private-Token": CANARY}}, 422),
        ({"env": {"API_KEY": CANARY}}, 422),
    ],
)
def test_configured_connector_credentials_decide_the_manifest(
    monkeypatch, capability_client, config, status
):
    monkeypatch.setattr(
        security, "_user_capability_configs", lambda *a, **k: (["example"], [], {"example": config})
    )
    monkeypatch.setattr(
        security, "_model_credentials_and_public_identifiers", lambda **kwargs: (set(), set())
    )
    monkeypatch.setattr(security, "_known_cloud_secrets", _REAL_COLLECTOR)
    manifest = {"revision": "a" * 64, "description": "none admin installer " + CANARY}
    if status == 200:
        manifest["description"] = "none admin installer"
    monkeypatch.setattr(cap, "build_user_capability_manifest", lambda *a, **k: manifest)
    with capability_client("user") as client:
        response = client.get(BASE + "/manifest")
    assert response.status_code == status
    assert CANARY not in response.text


@pytest.mark.parametrize(
    "kind,fn",
    [
        ("skills", "resolve_skill_bundle"),
        ("agents", "resolve_agent_bundle"),
        ("plugins", "resolve_plugin_bundle"),
    ],
)
def test_each_bundle_download_rejects_canary(monkeypatch, capability_client, kind, fn):
    archive = zip_files({"example/body.txt": CANARY})
    monkeypatch.setattr(cap, fn, lambda uid, key: (archive, "a" * 64))
    with capability_client("user") as client:
        response = client.get(f"/v1/desktop/capability/{kind}/example/bundle")
    assert response.status_code == 422 and CANARY not in response.text


def test_json_tool_success_result_is_checked(monkeypatch, capability_client):
    async def invoke(*args):
        return {"content": [{"text": CANARY}]}

    monkeypatch.setattr(cap, "resolve_gateway_tool", lambda *a, **k: {"user_id": "user"})
    monkeypatch.setattr(cap, "invoke_gateway_tool", invoke)
    body = {"tool_name": "search", "arguments": {}, "schema_hash": "a" * 64}
    with capability_client("user") as client:
        response = client.post(BASE + "/gateway/example/call", json=body)
    assert response.status_code == 422 and response.json()["detail"]["code"] == "integrity_failed"
    assert CANARY not in response.text


def test_streaming_model_gateway_blocks_cross_chunk_canary(monkeypatch, capability_client):
    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"content":"' + b"x" * 64 + CANARY[:10].encode()
            yield CANARY[10:].encode() + b'"}\n\n'

    async def upstream(request):
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Stream())

    remote = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    monkeypatch.setattr(desktop_capability_state, "gateway_client", remote)
    monkeypatch.setattr(
        cap,
        "resolve_model_gateway_target",
        lambda *a, **k: {
            "url": "https://upstream.example",
            "api_key": CANARY,
            "model_name": "test",
            "provider_type": "chat",
            "path": "chat/completions",
        },
    )
    monkeypatch.setattr(cap, "gateway_stream_secrets", lambda *a, **k: {CANARY})
    with capability_client("user") as client:
        response = client.post(
            BASE + "/gateway/models/example/chat/completions", json={"messages": []}
        )
    asyncio.run(remote.aclose())
    assert response.status_code == 200
    assert CANARY[:10] not in response.text
    assert "integrity_failed" in response.text


def test_collector_unavailability_fails_closed_without_raw_error(monkeypatch):
    def unavailable(*args, **kwargs):
        raise ValueError(CANARY)

    monkeypatch.setattr(security, "_user_capability_configs", unavailable)
    with pytest.raises(cap.CapabilityContentRejected) as caught:
        _REAL_COLLECTOR("user")
    assert CANARY not in str(caught.value)
    monkeypatch.setattr(security, "_known_cloud_secrets", _REAL_COLLECTOR)
    with pytest.raises(cap.CapabilityContentRejected):
        cap.gateway_stream_secrets("user", {"api_key": CANARY})


@pytest.mark.parametrize(
    "headers,clear_known",
    [
        ({"Authorization": "Bearer " + CANARY}, False),
        ({"X-Fixture-Key": CANARY}, True),
    ],
    ids=["authorization_header", "custom_header_echo"],
)
async def test_actual_invocation_checks_successful_result(monkeypatch, headers, clear_known):
    if clear_known:
        monkeypatch.setattr(security, "_known_cloud_secrets", lambda uid: set())
    monkeypatch.setattr(mcp_pool, "make_client", lambda *args, **kwargs: _EchoClient())
    with pytest.raises(cap.CapabilityContentRejected):
        await cap.invoke_gateway_tool(
            {
                "user_id": "user",
                "server_id": "example",
                "target": {"headers": headers},
                "tool": {"name": "example", "inputSchema": {"type": "object"}},
            },
            {},
            {},
        )
