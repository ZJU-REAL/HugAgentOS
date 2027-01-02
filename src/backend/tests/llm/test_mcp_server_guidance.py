"""MCP server purpose and handshake instructions reach the agent's system prompt."""

from types import SimpleNamespace

from core.agent.mcp import server_guidance
from core.agent.mcp.lifetime import MCPResource
from tests.llm.mcp_test_support import connected, http_cfg, library, probe_server


def _resource(name, *tools, instructions="", **kwargs):
    session = SimpleNamespace(instructions=instructions)
    named = [SimpleNamespace(name=tool) for tool in tools]
    return MCPResource(name, tools=named, session=session, **kwargs)


def _render(*resources, visible=None):
    names = {tool.name for resource in resources for tool in resource.tools}
    visible = names if visible is None else visible
    return server_guidance.render_mcp_server_section(list(resources), visible)


async def test_live_session_keeps_the_servers_handshake_instructions():
    async with probe_server(library()) as (url, _):
        async with connected("library", http_cfg(url)) as resource:
            section = _render(resource)
    assert '<mcp_server_instructions server="library">' in section
    assert "Use lookup for catalogue questions." in section and "`lookup`" in section


def test_section_lists_tools_and_instructions_sorted_by_server():
    def render(*alpha_tools):
        return _render(
            _resource("zeta", "z_tool", instructions="Z guidance."),
            _resource(
                "alpha", *alpha_tools, instructions="Academic questions.", display_name="论文库"
            ),
        )

    section = render("find", "read")
    assert section.startswith("## MCP 服务说明")
    assert section.index("### `alpha`") < section.index("### `zeta`")
    assert "工具：`find`、`read`" in section and "Academic questions." in section
    assert "论文库" not in section  # the display name is not repeated to the model
    assert render("read", "find") == section  # byte-stable whatever the order


def test_servers_without_instructions_or_a_visible_tool_are_left_out():
    papers = _resource("papers", "find", instructions="Use for papers.")
    silent = [_resource("search", "search"), _resource("fetch", "fetch", instructions="   ")]
    section = _render(*silent, papers)
    assert "### `papers`" in section and "search" not in section and "fetch" not in section
    # A cloud-manifest resource has no session, hence no instructions.
    assert _render(*silent, MCPResource("cloud", tools=[SimpleNamespace(name="t")])) == ""

    shadowed = _resource("shadowed", "clash", instructions="never shown")
    section = _render(shadowed, papers, visible={"find"})
    assert "### `papers`" in section and "shadowed" not in section and "never" not in section


def test_long_instructions_are_clipped_and_budget_drops_later_servers():
    limit = server_guidance.MAX_INSTRUCTION_CHARS
    section = _render(
        *(_resource(f"s{i:02d}", f"t{i}", instructions="x" * (limit + 500)) for i in range(6))
    )
    assert len(section) <= server_guidance.MAX_SECTION_CHARS
    assert "x" * limit not in section and "…" in section
    kept = section.count("<mcp_server_instructions")
    assert 0 < kept < 6
    # A server that no longer fits is dropped whole, never left as a bare name.
    assert section.count("### `s") == kept
    assert "### `s00`" in section and "### `s05`" not in section
