"""A tool the platform knows only by name must never reach the model.

A plugin manifest once overwrote probed schemas with its display-only list, and publishing
a site retried the same parameterless call until the run was cancelled.
"""

from __future__ import annotations


from core.capabilities.mcp.tool_metadata import has_usable_schema
from core.agent.mcp.gateway.cloud_manifest import manifest_tools
from core.capabilities.plugins.management.components import merge_tool_metadata as _merge_tool_metadata

REAL_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "src_dir": {"type": "string", "default": ""},
    },
    "required": ["title"],
}
ARGLESS_SCHEMA = {"type": "object", "properties": {}, "required": []}


def _cfg(tools):
    return {
        "schema_source": "cloud_manifest",
        "gateway_invoke_url": "https://cloud.example/api/v1/desktop/capability/gateway/s/call",
        "schema_hash": "hash",
        "manifest_tools": tools,
    }


def test_argument_less_tool_is_still_a_captured_schema():
    """A server may describe an argument-less tool tersely; that is not a gap."""
    assert not has_usable_schema({"name": "publish_site", "inputSchema": {}})
    assert has_usable_schema({"name": "list_sites", "inputSchema": {"type": "object"}})
    assert manifest_tools("s", _cfg([{"name": "list_sites", "inputSchema": {"type": "object"}}]))


def test_client_withholds_the_tool_it_cannot_describe():
    tools = manifest_tools("sites-site_publish", _cfg([
        {"name": "publish_site", "description": "发布站点"},
        {"name": "list_sites", "description": "查询站点", "inputSchema": ARGLESS_SCHEMA},
    ]))
    names = [tool.name for tool in tools]
    assert names == ["list_sites"], "参数丢失的工具不能交给模型"


def test_captured_schema_survives_a_plugin_upgrade():
    """Reinstalling or upgrading the plugin must not blank out probed schemas."""
    stored = [
        {"name": "publish_site", "description": "旧描述", "inputSchema": REAL_SCHEMA},
    ]
    manifest = [{"name": "publish_site", "description": "新描述"}, {"name": "unprobed", "description": ""}]

    merged = _merge_tool_metadata(stored, manifest)

    assert [item["name"] for item in merged] == ["publish_site", "unprobed"]
    assert not has_usable_schema(merged[1])
    assert merged[0]["description"] == "新描述", "清单描述应生效"
    assert merged[0]["inputSchema"] == REAL_SCHEMA, "探测到的参数 schema 不能被清单覆盖"
    assert has_usable_schema(merged[0])
