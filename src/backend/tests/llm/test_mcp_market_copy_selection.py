"""A session loads one copy of a marketplace MCP and survives tool-name clashes."""

from types import SimpleNamespace

import pytest
from core.capabilities.mcp import service as mcp_service
from core.llm.factory.tools import mcp_config
from core.llm.factory.tools.tool_surface import unique_mcp_tools

_COPY = {"transport": "streamable_http", "market_item": "products"}
_BOTH = ["sys_products", "mine_products"]


@pytest.mark.parametrize(
    "credentials,system_enabled,selected,winner",
    [
        ("admin", True, _BOTH, "sys_products"),
        ("installer", True, _BOTH, "mine_products"),
        (None, True, _BOTH, "mine_products"),
        ("admin", True, ["mine_products"], "mine_products"),  # a single copy is left alone
        ("admin", False, _BOTH, "mine_products"),  # a disabled system copy never wins
    ],
)
def test_one_copy_of_a_market_item_is_loaded(
    monkeypatch, credentials, system_enabled, selected, winner
):
    system = {"sys_products": {**_COPY, "owner_user_id": None}}
    service = SimpleNamespace(
        get_all_servers=lambda enabled_only=True: (
            system if system_enabled or not enabled_only else {}
        )
    )
    monkeypatch.setattr(
        mcp_service.McpServerConfigService, "get_instance", classmethod(lambda _cls: service)
    )
    mine = {**_COPY, "owner_user_id": "u1", "credential_source": credentials}
    owned = {"mine_products": {k: v for k, v in mine.items() if v}}
    keys = mcp_config.effective_mcp_server_keys(
        None, None, enabled_mcp_ids=selected, owned_servers=owned
    )
    assert keys == [winner]
    if winner == "sys_products":
        aliases = mcp_config.market_copy_aliases(keys, owned_servers=owned)
        required = mcp_config._required_mcp_server_keys(["mine_products"], keys, aliases)
        assert required == ["sys_products"]


def test_tool_name_clash_drops_the_later_copy_with_a_notice():
    def resource(display_name, *tools):
        named = [SimpleNamespace(name=tool) for tool in tools]
        return SimpleNamespace(name=display_name, display_name=display_name, tools=named)

    first = resource("产品数据", "view_text_file", "search_products", "get_profile")
    second = resource("企业数据", "search_products", "get_profile", "only_b")
    kept, notices = unique_mcp_tools({"view_text_file"}, [first, second])
    assert kept == [*first.tools[1:], second.tools[2]]
    assert "与「内置工具」重名" in notices[0]
    assert notices[1] == (
        "MCP「企业数据」的工具 search_products、get_profile "
        "与「产品数据」重名，本轮已忽略「企业数据」中的这些工具。"
    )
