"""MCP context tools rely on the agent's own argument validation, done once per call."""
from types import SimpleNamespace

import jsonschema
import pytest

from core.llm.mcp.context_tools import ContextTool


class _Client:
    def __init__(self):
        self.uris = []

    async def read_resource(self, uri, cache_mode=None):
        self.uris.append(uri)
        return SimpleNamespace(contents=[], meta=None)


def _template_tool():
    client = _Client()
    resource = SimpleNamespace(name="srv", session=SimpleNamespace(client=client))
    descriptor = SimpleNamespace(uri_template="report://by-name/{name}", description="report")
    return ContextTool(resource, "resource_template", descriptor, timeout=5), client


def test_template_schema_is_what_the_agent_validates_against():
    tool, _ = _template_tool()
    # AgentScope's Agent._execute_tool_call runs jsonschema.validate(parsed, tool.input_schema)
    # before any permission check or dispatch: a missing or unknown argument never reaches _read.
    jsonschema.validate({"name": "one"}, tool.input_schema)
    for bad in ({}, {"name": "one", "extra": "x"}, {"name": 3}):
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(bad, tool.input_schema)


@pytest.mark.asyncio
async def test_read_does_not_validate_again(monkeypatch):
    tool, client = _template_tool()
    calls = []
    monkeypatch.setattr(jsonschema, "validate", lambda *a, **k: calls.append(a))
    monkeypatch.setattr("core.llm.mcp.context_tools.envelope", lambda result: {})

    await tool._read(name="one")

    assert client.uris == ["report://by-name/one"]
    assert calls == []
