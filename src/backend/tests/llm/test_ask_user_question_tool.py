"""Model-facing contract tests for ``ask_user_question``."""

import pytest
from agentscope.tool import Toolkit
from core.agent.assembly.tools.definitions import ToolAssembly
from core.agent.tools import ask_user_question_tool as tool_module
from tests.llm.conftest import FakeToolkit, tool_payload


@pytest.mark.parametrize(
    ("changed", "expected"),
    [
        ({}, True),
        ({"top_level_chat": False}, False),
        ({"turbo_mode": True}, False),
        ({"disable_tools": True}, False),
        ({"chat_id": None}, False),
    ],
)
def test_registration_policy_only_allows_standard_interactive_root(changed, expected):
    root = {"top_level_chat": True, "turbo_mode": False, "disable_tools": False, "chat_id": "c"}
    assert tool_module.should_register_ask_user_question(**{**root, **changed}) is expected


async def test_registered_schema_matches_dsh_model_contract():
    tools = ToolAssembly()
    tool_module.register_ask_user_question(tools, chat_id="chat-schema", interactive=True)
    [schema] = await Toolkit(tools=list(tools)).get_tool_schemas()
    assert schema["function"]["name"] == "ask_user_question"
    parameters = schema["function"]["parameters"]
    question = parameters["$defs"]["AskUserQuestionItem"]
    option = parameters["$defs"]["AskUserQuestionOption"]
    fields = {name: spec.get("type") for name, spec in question["properties"].items()}
    assert fields == {
        "id": "string",
        "question": "string",
        "header": "string",
        "options": "array",
        "multi_select": "boolean",
    }
    assert {k: v["type"] for k, v in option["properties"].items()} == {
        "label": "string",
        "description": "string",
    }
    assert question["additionalProperties"] is option["additionalProperties"] is True
    assert question["required"] == ["id", "question"] and option["required"] == ["label"]
    assert "maxItems" not in parameters["properties"]["questions"]


async def _ask(monkeypatch, outcome, questions):
    asked = {}

    async def fake_ask(**kwargs):
        asked.update(kwargs)
        return outcome

    monkeypatch.setattr(tool_module.user_questions, "ask", fake_ask)
    toolkit = FakeToolkit()
    tool_module.register_ask_user_question(toolkit, chat_id="chat-tool", interactive=True)
    response = await toolkit.fn(questions)
    assert asked["chat_id"] == "chat-tool" and asked["interactive"] is True
    return response


async def test_tool_returns_structured_answer_from_suspended_service(monkeypatch):
    answer = {
        "id": "scope",
        "selected": ["current"],
        "selected_labels": ["仅当前页面"],
        "custom": "整体偏蓝色",
        "skipped": False,
    }
    options = [{"label": "仅当前页面"}, {"label": "全部页面"}]
    question = {"id": "scope", "question": "修改范围？", "multi_select": True, "options": options}
    outcome = {"status": "answered", "answers": [answer]}
    assert tool_payload(await _ask(monkeypatch, outcome, [question])) == {
        "answers": [{"id": "scope", "selected": ["仅当前页面"], "custom": "整体偏蓝色"}]
    }


@pytest.mark.parametrize(
    ("status", "code"),
    [
        ("cancelled", "ASK_CANCELLED"),
        ("timeout", "ASK_TIMEOUT"),
        ("blocked_non_interactive", "NO_PROVIDER"),
    ],
)
async def test_tool_surfaces_non_answer_outcomes_without_retry_loop(monkeypatch, status, code):
    outcome = {"status": status, "answers": []}
    response = await _ask(monkeypatch, outcome, [{"id": "continue", "question": "继续吗？"}])
    assert response.state.value == "error" and response.metadata["error"]["code"] == code
    assert response.content[0].text.startswith("Error: ")
