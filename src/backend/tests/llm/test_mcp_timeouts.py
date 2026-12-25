from types import SimpleNamespace

import pytest
from core.capabilities.mcp.service import McpServerConfigService
from core.llm.mcp.client import _http_transport_timeout, make_client

_HTTP = {"transport": "streamable_http", "url": "http://mcp/mcp/"}


@pytest.mark.parametrize(
    "name,config,execution,transport",
    [
        ("retrieve_dataset_content", _HTTP, 75.0, 80.0),
        ("custom", {**_HTTP, "execution_timeout": 240, "transport_timeout": 250}, 240.0, 250.0),
        ("stdio-tool", {"transport": "stdio", "command": "python", "args": []}, 90.0, None),
    ],
)
def test_every_client_has_a_hard_execution_deadline(
    monkeypatch, name, config, execution, transport
):
    monkeypatch.delenv("KB_MCP_EXECUTION_TIMEOUT_SECONDS", raising=False)
    monkeypatch.setenv("MCP_TOOL_EXECUTION_TIMEOUT_SECONDS", "90")
    client = make_client(name, dict(config))
    assert client.read_timeout_seconds == execution
    if transport:
        assert _http_transport_timeout(name, config, execution) == transport


def test_database_extra_config_exposes_timeout_overrides(monkeypatch):
    timeouts = {"execution_timeout": 180, "transport_timeout": 190}
    row = SimpleNamespace(
        **_HTTP,
        headers={},
        extra_config=timeouts,
        source_plugin=None,
        owner_user_id=None,
        server_id="remote",
        display_name="Remote",
        description="",
    )
    service = McpServerConfigService()
    monkeypatch.setattr(service, "_build_env", lambda _row: {})
    config = service._row_to_config(row)
    assert {key: config[key] for key in timeouts} == timeouts
