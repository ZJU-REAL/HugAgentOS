"""The tool list stored on an MCP server row: capture, hash and completeness."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from core.capabilities.manifest_protocol import public_tool_schema


def snapshot_tool(tool):
    return public_tool_schema(tool.model_dump(by_alias=True, mode="json"))


def tool_snapshot_hash(tools):
    normalized = sorted([public_tool_schema(t) for t in tools or []], key=lambda t: t["name"])
    return hashlib.sha256(
        json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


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
