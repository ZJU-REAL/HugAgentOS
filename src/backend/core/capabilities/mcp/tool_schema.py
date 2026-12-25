"""Interpret server tool schema metadata without loading the SDK."""
from typing import Any

def has_usable_schema(tool: Any) -> bool:
    """Whether a manifest tool entry carries the server's real ``inputSchema``.

    A tool known only by name and description (a plugin manifest entry) must not be
    handed to a model: with no parameters declared, every call arrives blank.

    What counts is whether a schema was captured, not whether it declares parameters:
    a server may describe an argument-less tool as ``{"type": "object"}``.
    """
    if not isinstance(tool, dict):
        return False
    schema = tool.get("inputSchema") or tool.get("input_schema")
    return isinstance(schema, dict) and bool(schema)
