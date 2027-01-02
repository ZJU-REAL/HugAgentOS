from core.agent.assembly.tools.mcp_config import required_mcp_server_keys
from core.agent.turn.preparation.skills import build_skill_injection
from core.chat.admission.request_context import build_user_extra_data
from core.chat.schemas import ChatRequest
from pydantic import ValidationError


def test_connector_selection_is_persisted_in_user_message_metadata():
    request = ChatRequest(
        chat_id="connector-chat",
        message="查询今天的天气",
        connector_id="internet_search",
        connector_name="联网搜索",
    )

    extra = build_user_extra_data(request)

    assert "mcp_ids" not in extra
    assert extra["connector_id"] == "internet_search"
    assert extra["connector_name"] == "联网搜索"


def test_connector_display_name_cannot_bypass_the_enforceable_id():
    try:
        ChatRequest(
            chat_id="connector-chat",
            message="查询今天的天气",
            connector_name="联网搜索",
        )
    except ValidationError as exc:
        assert "connector_id is required" in str(exc)
    else:  # pragma: no cover - fail closed if validation regresses
        raise AssertionError("connector_name without connector_id must be rejected")


def test_datasource_connector_resolves_to_its_own_server_key():
    # Each data source is its own ``db_<id>`` server: no umbrella expansion.
    assert required_mcp_server_keys(
        ["db_ds1", "db_missing"],
        ["internet_search", "db_ds1", "db_ds2"],
    ) == ["db_ds1"]


def test_connector_selection_builds_a_direct_activation_hint():
    hint = build_skill_injection(
        {
            "mcp_ids": ["internet_search"],
            "connector_id": "internet_search",
            "connector_name": "联网搜索",
        }
    )
    assert "用户已显式选择连接器「联网搜索」" in hint["content"]
    assert "请优先" in hint["content"]
    assert "系统会强制" not in hint["content"]
    assert "本插件包含" not in hint["content"]
