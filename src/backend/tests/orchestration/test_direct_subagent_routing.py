from types import SimpleNamespace

import core.agent_runtime.direct as direct
import core.agent_runtime.events as events
import core.agent_runtime.runner as runner
import core.agent_runtime.targets as targets
import core.auth.users as user_service_module
import core.capabilities.agents.edition as service_module
import pytest
from core.agent_runtime.integrations import memory_session as memory_session_module
from core.chat.operations.agent_targets import _resolve_chat_agent_targets, _strip_direct_mention_prefix
from core.chat.schemas import ChatRequest
from core.chat.subagent_routing import parse_explicit_subagent_command
from core.harness import log_context
from core.llm.subagents.tool import _shared_ontology_runtime, build_explicit_subagent_command_hint
from fastapi import HTTPException
from tests.orchestration.conftest import no_session_memory


class _FakeUserAgentService:
    def __init__(self, _db):
        self.items = [{"agent_id": "ua_risk", "name": "企业风险分析", "is_enabled": True}]

    def get_by_id(self, agent_id: str, *, user_id: str):
        assert user_id == "user_1"
        for item in self.items:
            if item["agent_id"] == agent_id:
                return item
        raise LookupError(agent_id)

    def list_for_user(self, user_id: str):
        assert user_id == "user_1"
        return list(self.items)


class _FakeUserService:
    disabled_ids: set[str] = set()

    def __init__(self, _db):
        pass

    def get_disabled_builtin_subagent_ids(self, user_id: str):
        assert user_id == "user_1"
        return set(self.disabled_ids)


@pytest.fixture(autouse=True)
def _stub_agent_services(monkeypatch):
    monkeypatch.setattr(user_service_module, "UserService", _FakeUserService)
    monkeypatch.setattr(service_module, "UserAgentService", _FakeUserAgentService)


@pytest.mark.parametrize(
    ("request_kwargs", "disabled_builtins", "expected_mention_id", "expected_mention_name", "expected_exec_msg", "expected_cmd_id", "check_agent_id_none"),
    [
        pytest.param(
            {"message": "@旧名称 分析企业风险", "mention_agent_id": "ua_risk", "mention_name": "旧名称"},
            set(), "ua_risk", "企业风险分析", "分析企业风险", None, True,
            id="explicit_mention_id_resolves_per_turn",
        ),
        pytest.param(
            {"message": "@企业风险分析 分析企业风险", "mention_name": "企业风险分析"},
            set(), "ua_risk", None, "分析企业风险", None, False,
            id="legacy_mention_name_resolves_unique_agent",
        ),
        pytest.param(
            {"message": "调用企业风险分析子智能体 分析杭州量知的风险"},
            set(), None, None, "分析杭州量知的风险", "ua_risk", False,
            id="natural_language_command_resolved_by_chat_route",
        ),
        pytest.param(
            {"message": "调用探索员子智能体 查清登录失败的代码路径"},
            set(), None, None, "查清登录失败的代码路径", "builtin.explorer", False,
            id="builtin_subagent_natural_language_without_db_row",
        ),
        pytest.param(
            {"message": "@探索员 查清登录失败的代码路径", "mention_agent_id": "builtin.explorer", "mention_name": "探索员"},
            {"builtin.explorer"}, "builtin.explorer", "探索员", "查清登录失败的代码路径", None, False,
            id="disabled_builtin_subagent_explicitly_targeted",
        ),
    ],
)
def test_chat_agent_target_resolution(
    monkeypatch, request_kwargs, disabled_builtins, expected_mention_id, expected_mention_name, expected_exec_msg, expected_cmd_id, check_agent_id_none
):
    if disabled_builtins:
        class _DisabledUserService(_FakeUserService):
            disabled_ids = disabled_builtins

        monkeypatch.setattr(user_service_module, "UserService", _DisabledUserService)

    request = ChatRequest(chat_id="chat_1", **request_kwargs)
    resolved, persistent_name, execution_message, explicit_command = _resolve_chat_agent_targets(
        SimpleNamespace(), request, "user_1"
    )

    assert persistent_name is None
    if check_agent_id_none:
        assert resolved.agent_id is None
    assert resolved.mention_agent_id == expected_mention_id
    if expected_mention_name is not None or expected_cmd_id == "ua_risk":
        assert resolved.mention_name == expected_mention_name
    assert execution_message == expected_exec_msg
    if expected_cmd_id is None:
        assert explicit_command is None
    else:
        assert explicit_command is not None
        assert explicit_command.agent_id == expected_cmd_id


def test_unknown_mention_target_is_rejected():
    request = ChatRequest(chat_id="chat_1", message="分析企业风险", mention_agent_id="ua_missing")
    with pytest.raises(HTTPException) as exc_info:
        _resolve_chat_agent_targets(SimpleNamespace(), request, "user_1")
    assert exc_info.value.status_code == 403


def test_direct_mention_prefix_is_not_sent_to_target_agent():
    assert (
        _strip_direct_mention_prefix("@企业风险分析 分析杭州量知是否存在企业风险", "企业风险分析")
        == "分析杭州量知是否存在企业风险"
    )
    assert _strip_direct_mention_prefix("普通问题", "企业风险分析") == "普通问题"


@pytest.mark.parametrize(
    ("message", "expected_task"),
    [
        ("调用企业风险分析子智能体 分析杭州量知的风险", "分析杭州量知的风险"),
        ("请调用「企业风险分析」子智能体：核查示例公司经营异常", "核查示例公司经营异常"),
        ("调用企业风险分析，帮我评估某企业风险", "评估某企业风险"),
    ],
)
def test_explicit_natural_language_command_routes_unique_agent(message, expected_task):
    command = parse_explicit_subagent_command(
        message, [{"agent_id": "ua_risk", "name": "企业风险分析", "is_enabled": True}]
    )
    assert command is not None
    assert command.agent_id == "ua_risk"
    assert command.task == expected_task


@pytest.mark.parametrize(
    "message",
    [
        "企业风险分析子智能体有什么能力",
        "调用企业风险分析子智能体是否合适？",
        "讨论一下调用企业风险分析子智能体的方案",
    ],
)
def test_agent_discussion_does_not_trigger_direct_routing(message):
    assert (
        parse_explicit_subagent_command(
            message, [{"agent_id": "ua_risk", "name": "企业风险分析", "is_enabled": True}]
        )
        is None
    )


def test_duplicate_agent_name_does_not_trigger_ambiguous_direct_routing():
    assert (
        parse_explicit_subagent_command(
            "调用企业风险分析子智能体 分析杭州量知的风险",
            [
                {"agent_id": "ua_risk_1", "name": "企业风险分析", "is_enabled": True},
                {"agent_id": "ua_risk_2", "name": "企业风险分析", "is_enabled": True},
            ],
        )
        is None
    )


def test_disabled_agent_is_absent_by_default_and_added_only_when_explicit():
    custom = [{"agent_id": "ua_off", "name": "停用智能体", "is_enabled": False}]
    default_visible = targets._runtime_visible_subagents(custom, {}, {"builtin.explorer"}, [])
    explicit_visible = targets._runtime_visible_subagents(
        custom, {}, {"builtin.explorer"}, ["builtin.explorer", "ua_off"]
    )

    assert "builtin.explorer" not in {item["agent_id"] for item in default_visible}
    assert "ua_off" not in {item["agent_id"] for item in default_visible}
    assert {"builtin.explorer", "ua_off"}.issubset({item["agent_id"] for item in explicit_visible})


def test_parent_and_child_share_the_same_ontology_runtime_object():
    runtime = {"enabled": True, "governance_run_id": "ontog_shared", "review_level": "checkpoint"}
    agent_ref = {"agent": SimpleNamespace(state=SimpleNamespace(ontology_runtime=runtime))}

    child_runtime = _shared_ontology_runtime(agent_ref)

    assert child_runtime is runtime
    child_runtime["review_level"] = "committee"
    assert runtime["review_level"] == "committee"


def test_only_persistent_agent_chat_uses_direct_route():
    assert (
        targets._direct_agent_id_from_context(
            {"agent_id": None, "mention_agent_id": "ua_risk", "direct_agent_id": "ua_risk"}
        )
        is None
    )
    assert (
        targets._direct_agent_id_from_context({"agent_id": "ua_risk", "direct_agent_id": "ua_risk"})
        == "ua_risk"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("user_message", "extra_context", "forbid_direct"),
    [
        pytest.param(
            "分析企业风险",
            {"agent_id": None, "mention_agent_id": "ua_risk", "direct_agent_id": "ua_risk"},
            True,
            id="mention_keeps_main_model_stream",
        ),
        pytest.param(
            "分析杭州量知的风险",
            {
                "explicit_subagent_command": {
                    "agent_id": "ua_risk",
                    "agent_name": "企业风险分析",
                    "task": "分析杭州量知的风险",
                }
            },
            False,
            id="natural_language_command_keeps_main_model_stream",
        ),
    ],
)
async def test_subagent_triggers_keep_normal_main_model_stream(
    monkeypatch, user_message, extra_context, forbid_direct
):
    monkeypatch.setattr(memory_session_module, "open_session_memory", no_session_memory)
    if forbid_direct:
        async def _unexpected_direct(**_kwargs):
            raise AssertionError("@mention must not bypass the main model")
            yield  # pragma: no cover

        monkeypatch.setattr(direct, "_astream_subagent_direct", _unexpected_direct)

    stream = runner.astream_chat_workflow(
        session_messages=[{"role": "user", "content": user_message}],
        user_message=user_message,
        context={"user_id": "user_1", "chat_id": "chat_1", "ontology_runtime": {}, **extra_context},
    )

    first = await anext(stream)
    await stream.aclose()

    assert first["type"] == "thinking"
    assert "分析" in first["message"]


def test_explicit_command_hint_guides_subagent_usage():
    hint = build_explicit_subagent_command_hint(
        [{"agent_id": "ua_risk", "name": "企业风险分析"}], "ua_risk"
    )
    assert "call_subagent" in hint
    assert 'agent_id="ua_risk"' in hint
    assert "请优先" in hint
    assert "不得调用其他工具" not in hint
    assert "下一个工具调用" not in hint


@pytest.mark.asyncio
async def test_subagent_log_scope_is_closed_before_outer_stream_yields():
    async def source():
        assert log_context.current_subagent_log_id() == "sublog_1"
        yield ("text_delta", "first")
        assert log_context.current_subagent_log_id() == "sublog_1"
        yield ("text_delta", "second")

    iterator = source().__aiter__()
    assert await events._anext_in_subagent_log_scope(iterator, "sublog_1") == ("text_delta", "first")
    assert log_context.current_subagent_log_id() is None
    assert await events._anext_in_subagent_log_scope(iterator, "sublog_1") == ("text_delta", "second")
    assert log_context.current_subagent_log_id() is None
    with pytest.raises(StopAsyncIteration):
        await events._anext_in_subagent_log_scope(iterator, "sublog_1")
    assert log_context.current_subagent_log_id() is None


@pytest.mark.parametrize("message", ["你好", "分析这个问题", "讲解如何调用子智能体", "  hello  "])
def test_ordinary_message_does_not_load_agent_catalog(monkeypatch, message):
    class UnexpectedCatalog:
        def __init__(self, _db):
            raise AssertionError("ordinary messages must not load the delegate catalog")

    monkeypatch.setattr(service_module, "UserAgentService", UnexpectedCatalog)
    request = ChatRequest(chat_id="chat_1", message=message)
    resolved, name, execution_message, command = _resolve_chat_agent_targets(
        SimpleNamespace(), request, "user_1"
    )
    assert resolved is request
    assert name is None
    assert execution_message == request.message
    assert command is None
