"""MCP context tools rely on the agent's own argument validation, done once per call."""

from types import SimpleNamespace

import jsonschema
import pytest
from core.agent.mcp.context_tools import ContextTool


def test_template_schema_is_what_the_agent_validates_against():
    # AgentScope's Agent._execute_tool_call runs jsonschema.validate(parsed, tool.input_schema)
    # before any permission check or dispatch: a missing or unknown argument never reaches _read.
    resource = SimpleNamespace(name="srv", session=SimpleNamespace(client=None))
    template = SimpleNamespace(uri_template="report://by-name/{name}", description="report")
    schema = ContextTool(resource, "resource_template", template, timeout=5).input_schema
    jsonschema.validate({"name": "one"}, schema)
    for bad in ({}, {"name": "one", "extra": "x"}, {"name": 3}):
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(bad, schema)
