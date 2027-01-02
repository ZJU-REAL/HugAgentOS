"""思考字段 ``reasoning_content`` 与 ``reasoning`` 都认；回传用端点自己的，配置期探一次。

经网关接入的 DeepSeek 输出 ``reasoning``，官方输出 ``reasoning_content``。主对话模型沿用
AgentScope 自带的解析器，这里钉住它在锁定版本上同样两个字段都读。
"""

from __future__ import annotations

import json
from datetime import datetime
from types import SimpleNamespace

import httpx
import pytest
from agentscope.message import Msg, TextBlock, ThinkingBlock, ToolCallBlock
from openai.types.chat import ChatCompletion, ChatCompletionChunk
from openai.types.chat.chat_completion_chunk import ChoiceDelta

from core.models.probing.reasoning_field import autofill_reasoning_field, probe_chat_reasoning_field
from core.models.probing.target import ProbeTarget
from core.models.providers.openai_compat import OpenAICompatChatModel
from core.models.thinking.reasoning_fields import chat_reasoning, chat_reasoning_text
from tests.llm.test_openai_provider import make_model
from tests.llm.test_responses_thinking_stream import EventStream

# ── 读取 ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "payload,expected",
    [
        ({"reasoning_content": "甲"}, ("reasoning_content", "甲")),
        ({"reasoning": "乙"}, ("reasoning", "乙")),
        ({"reasoning_content": "甲", "reasoning": "乙"}, ("reasoning_content", "甲")),
        ({"reasoning_content": "", "reasoning": "乙"}, ("reasoning", "乙")),
        ({"reasoning_content": None, "reasoning": "乙"}, ("reasoning", "乙")),
        ({"reasoning": {"effort": "high"}}, ("", "")),
        ({"content": "答案"}, ("", "")),
    ],
)
def test_both_fields_are_read_from_dicts_and_sdk_objects(payload, expected):
    assert chat_reasoning(payload) == expected
    assert chat_reasoning(SimpleNamespace(**payload)) == expected
    assert chat_reasoning(ChoiceDelta(**payload)) == expected
    assert chat_reasoning_text(payload) == expected[1]


def _model(**kw) -> OpenAICompatChatModel:
    protocol = "chat_completions"
    return make_model(provider="openai_compatible", model="m", api_protocol=protocol, **kw)


def _completion(cls, kind, **choice):
    return cls.model_validate(
        {
            "id": "c1",
            "created": 0,
            "model": "m",
            "object": kind,
            "choices": [{"index": 0, "finish_reason": None, **choice}],
        }
    )


@pytest.mark.parametrize("field", ["reasoning_content", "reasoning"])
async def test_agentscope_parses_thinking_on_either_field(field):
    chunks = [
        _completion(ChatCompletionChunk, "chat.completion.chunk", delta=delta)
        for delta in ({field: "先想"}, {field: "一下"}, {"content": "答案"})
    ]
    message = {"role": "assistant", "content": "答案", field: "先想一下"}
    whole = _completion(ChatCompletion, "chat.completion", finish_reason="stop", message=message)

    now = datetime.now()
    streamed = [r async for r in _model()._parse_stream_response(now, EventStream(chunks))]
    for responses in (streamed, [_model()._parse_completion_response(now, whole)]):
        blocks = [block for response in responses for block in response.content]
        assert "".join(b.thinking for b in blocks if isinstance(b, ThinkingBlock)) == "先想一下"
        assert "".join(b.text for b in blocks if isinstance(b, TextBlock)) == "答案"


# ── 回传 ─────────────────────────────────────────────────────────────────────


def _assistant() -> Msg:
    # 只有同一 provider / model / 协议产出的思考才会回传（ReasoningReplayMixin）。
    thinking = ThinkingBlock(
        type="thinking",
        thinking="查一下",
        provider="openai_compatible",
        model="m",
        protocol="openai_chat",
    )
    return Msg(
        name="assistant",
        role="assistant",
        content=[thinking, ToolCallBlock(type="tool_call", id="c1", name="t", input="{}")],
    )


@pytest.mark.parametrize(
    "probed,sent,absent",
    [
        ("reasoning", "reasoning", "reasoning_content"),
        ("reasoning_content", "reasoning_content", "reasoning"),
        # 未探测 / 探测时没见到思考：保持原有的 reasoning_content。
        (None, "reasoning_content", "reasoning"),
        ("", "reasoning_content", "reasoning"),
    ],
)
async def test_history_is_handed_back_on_the_probed_field(probed, sent, absent):
    model = _model() if probed is None else _model(reasoning_field=probed)
    rows = await model.formatter.format([_assistant()])

    assert rows[0][sent] == "查一下"
    assert absent not in rows[0]


# ── 配置期探测 ───────────────────────────────────────────────────────────────


def _sse(*deltas) -> bytes:
    lines = [f"data: {json.dumps({'choices': [{'delta': d}]})}\n\n" for d in deltas]
    return ("".join(lines) + "data: [DONE]\n\n").encode()


@pytest.fixture
def upstream(mock_httpx_transport):
    state = {"status": 200, "body": b"", "requests": []}

    def handler(request: httpx.Request) -> httpx.Response:
        if state["status"] is None:
            raise httpx.ConnectError("down")
        state["requests"].append(json.loads(request.content))
        return httpx.Response(state["status"], content=state["body"])

    mock_httpx_transport(handler)
    return state


@pytest.mark.parametrize(
    "deltas,status,expected",
    [
        ([{"role": "assistant"}, {"reasoning": "想"}, {"content": "2"}], 200, "reasoning"),
        ([{"reasoning_content": "想"}, {"content": "2"}], 200, "reasoning_content"),
        # 答案先到 = 不思考；被拒绝或连不上 = 没有结论。
        ([{"content": "2"}, {"reasoning": "后来的"}], 200, ""),
        ([], 401, None),
        ([], None, None),
    ],
)
async def test_probe_names_the_field_thinking_arrives_on(upstream, deltas, status, expected):
    upstream.update(body=_sse(*deltas), status=status)

    found = await probe_chat_reasoning_field(
        ProbeTarget("openai_compatible", "http://up.test/v1/", "k", "deepseek")
    )

    assert found == expected
    for request in upstream["requests"]:
        assert request["stream"] is True
        assert request["chat_template_kwargs"] == {"enable_thinking": True}


@pytest.mark.parametrize(
    "extra,recorded",
    [
        ({"api_protocol": "chat_completions"}, "reasoning"),
        ({"api_protocol": "chat_completions", "reasoning_field": "reasoning_content"}, None),
        ({"api_protocol": "responses"}, None),
    ],
)
async def test_autofill_probes_only_unrecorded_chat_endpoints(upstream, extra, recorded):
    upstream["body"] = _sse({"reasoning": "想"})
    expected = {**extra, "reasoning_field": recorded} if recorded else dict(extra)

    wrote = await autofill_reasoning_field(
        ProbeTarget("openai_compatible", "http://up.test/v1", "k", "m", extra=extra)
    )

    assert wrote is bool(recorded)
    assert extra == expected
    assert len(upstream["requests"]) == bool(recorded)
