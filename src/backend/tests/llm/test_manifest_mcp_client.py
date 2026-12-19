from __future__ import annotations

import json

import httpx
import pytest
from agentscope.message import ToolResultState
from core.capabilities.manifest_protocol import CapabilityManifestError, build_manifest, canonical_hash, validate_manifest
from core.llm.tools.cloud_manifest import manifest_tools

_INVOKE_URL = "https://cloud.example/api/v1/desktop/capability/gateway/search/call"


def _tools() -> list[dict]:
    return [{"name": "search", "description": "Search cloud data", "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}]


def _config(transport: httpx.AsyncBaseTransport | None = None) -> dict:
    tools = _tools()
    return {
        "transport": "streamable_http",
        "url": _INVOKE_URL,
        "schema_source": "cloud_manifest",
        "gateway_invoke_url": _INVOKE_URL,
        "manifest_tools": tools,
        "schema_hash": canonical_hash(tools),
        "headers": {"Authorization": "Bearer capability-token", "X-Chat-Id": "chat-1"},
        "execution_timeout": 30,
        **({"gateway_transport": transport} if transport is not None else {}),
    }


def test_protocol_accepts_only_a_complete_current_dynamic_manifest():
    tools = _tools()
    manifest = build_manifest([{"server_id": "search", "component": "search", "tools": tools, "schema_hash": canonical_hash(tools)}])
    assert validate_manifest(manifest) == manifest
    for broken in ({"version": 1, "servers": []}, {**manifest, "revision": "0" * 64}):
        with pytest.raises(CapabilityManifestError):
            validate_manifest(broken)


@pytest.mark.asyncio
async def test_manifest_client_lists_cloud_schemas_without_network():
    def _forbid(_request):  # pragma: no cover
        raise AssertionError("schema listing must not perform network I/O")

    tools = manifest_tools("search", _config(httpx.MockTransport(_forbid)))
    assert [tool.name for tool in tools] == ["search"] and tools[0].input_schema["required"] == ["query"]


def test_incomplete_manifest_config_is_rejected_not_compatibility_routed():
    config = {**_config(), "manifest_tools": ["search"]}
    with pytest.raises(ValueError, match="Invalid manifest tool entry"):
        manifest_tools("search", config)


@pytest.mark.asyncio
async def test_manifest_tool_calls_json_gateway_with_current_schema_hash():
    captured: dict = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        captured.update(url=str(request.url), headers=dict(request.headers), json=json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "code": 10000,
                "data": {"content": [{"type": "text", "text": "cloud result"}], "state": "running", "is_last": True, "metadata": {"origin": "cloud"}, "id": "chunk-1"},
            },
        )

    config = _config(httpx.MockTransport(handler))
    result = await manifest_tools("search", config)[0](query="hello")
    assert captured["url"].endswith("/gateway/search/call")
    assert captured["headers"]["authorization"] == "Bearer capability-token"
    assert captured["json"] == {"tool_name": "search", "arguments": {"query": "hello"}, "schema_hash": config["schema_hash"]}
    assert result.content[0].text == "cloud result" and result.state == ToolResultState.RUNNING
