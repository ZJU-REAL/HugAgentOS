"""Assistant history keeps the reasoning_content that thinking-mode endpoints demand.

Regression pin for "the answer is cut off right after the tools finish": DeepSeek V4 in
thinking mode rejects any request whose assistant messages lost the reasoning they
produced, and those are only sent back when the turn called a tool.
"""

import pytest
from agentscope.formatter import OpenAIChatFormatter
from agentscope.message import Msg, TextBlock, ThinkingBlock, ToolCallBlock, ToolResultBlock

from core.models.chat.factory import ReasoningEchoChatFormatter
from core.models.chat.responses import ResponsesReplayFormatter
from tests.llm.test_openai_provider import make_model


def _call(call_id):
    return ToolCallBlock(type="tool_call", id=call_id, name="paper_search", input="{}")


def _result(call_id):
    return ToolResultBlock(type="tool_result", id=call_id, name="paper_search", output="4 篇")


def _think(text):
    return ThinkingBlock(type="thinking", thinking=text)


_ANSWER = TextBlock(type="text", text="最终答案")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "content,reasoning",
    [
        # AgentScope extends one Msg over the whole ReAct loop; each step keeps only its own.
        (
            [_think("A"), _call("c1"), _result("c1")]
            + [_think("B"), _call("c2"), _result("c2"), _think("C"), _ANSWER],
            ["A", "B", "C"],
        ),
        # Parallel calls are one step: a single assistant row carries both.
        ([_think("并行"), _call("c1"), _call("c2"), _result("c1"), _result("c2")], ["并行"]),
        # Endpoints that never emit reasoning get the stock formatter's request.
        ([_ANSWER], [None]),
    ],
    ids=["react-steps", "parallel-calls", "no-thinking"],
)
async def test_each_step_carries_only_its_own_reasoning(content, reasoning):
    msgs = [
        Msg(name="user", content=[TextBlock(type="text", text="查一下")], role="user"),
        Msg(name="assistant", content=content, role="assistant"),
    ]
    echoed = await ReasoningEchoChatFormatter().format(msgs)

    assistants = [row for row in echoed if row["role"] == "assistant"]
    assert [row.get("reasoning_content") for row in assistants] == reasoning
    # The echo only adds that field; rows are never dropped, merged or annotated elsewhere.
    stripped = [
        {k: v for k, v in row.items() if row["role"] != "assistant" or k != "reasoning_content"}
        for row in echoed
    ]
    assert stripped == await OpenAIChatFormatter().format(msgs)


@pytest.mark.parametrize(
    "provider,protocol,formatter",
    [
        ("openai_compatible", "chat_completions", ReasoningEchoChatFormatter),
        ("deepseek", "chat_completions", ReasoningEchoChatFormatter),
        ("openai", "chat_completions", ReasoningEchoChatFormatter),
        ("openai_compatible", "responses", ResponsesReplayFormatter),
    ],
)
def test_every_model_hands_its_reasoning_back_without_configuration(provider, protocol, formatter):
    model = make_model(provider=provider, api_protocol=protocol)
    assert isinstance(model.formatter, formatter)
