import json

import httpx
import pytest
from agentscope.message import ToolResultState
from core.agent.mcp.gateway.cloud_manifest import manifest_tools
from core.capabilities.manifest_protocol import (
    CapabilityManifestError,
    build_manifest,
    canonical_hash,
    validate_manifest,
)

_INVOKE_URL = "https://cloud.example/api/v1/desktop/capability/gateway/search/call"
_SCHEMA = {
    "type": "object",
    "properties": {"query": {"type": "string"}},
    "required": ["query"],
}
_TOOLS = [{"name": "search", "description": "Search cloud data", "inputSchema": _SCHEMA}]


def _config(transport: httpx.AsyncBaseTransport | None = None) -> dict:
    return {
        "transport": "streamable_http",
        "url": _INVOKE_URL,
        "schema_source": "cloud_manifest",
        "gateway_invoke_url": _INVOKE_URL,
        "manifest_tools": _TOOLS,
        "schema_hash": canonical_hash(_TOOLS),
        "headers": {"Authorization": "Bearer capability-token", "X-Chat-Id": "chat-1"},
        "execution_timeout": 30,
        **({"gateway_transport": transport} if transport is not None else {}),
    }


def test_only_a_complete_current_manifest_is_accepted():
    server = {"server_id": "search", "component": "search", "tools": _TOOLS}
    manifest = build_manifest([{**server, "schema_hash": canonical_hash(_TOOLS)}])
    assert validate_manifest(manifest) == manifest
    for broken in ({"version": 1, "servers": []}, {**manifest, "revision": "0" * 64}):
        with pytest.raises(CapabilityManifestError):
            validate_manifest(broken)
    with pytest.raises(ValueError, match="Invalid manifest tool entry"):
        manifest_tools("search", {**_config(), "manifest_tools": ["search"]})


async def test_manifest_tool_calls_json_gateway_with_current_schema_hash():
    requests = []
    chunk = {
        "content": [{"type": "text", "text": "cloud result"}],
        "state": "running",
        "is_last": True,
        "metadata": {"origin": "cloud"},
        "id": "chunk-1",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"code": 10000, "data": chunk})

    config = _config(httpx.MockTransport(handler))
    [tool] = manifest_tools("search", config)
    assert tool.name == "search" and tool.input_schema["required"] == ["query"]
    assert requests == []  # listing cloud schemas needs no network
    result = await tool(query="hello")
    [request] = requests
    assert str(request.url) == _INVOKE_URL
    assert request.headers["authorization"] == "Bearer capability-token"
    assert json.loads(request.content) == {
        "tool_name": "search",
        "arguments": {"query": "hello"},
        "schema_hash": config["schema_hash"],
    }
    assert result.content[0].text == "cloud result" and result.state == ToolResultState.RUNNING
