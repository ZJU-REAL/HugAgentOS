"""思考字段 ``reasoning_content`` 与 ``reasoning`` 都认；回传用端点自己的，配置期探一次。

读取：项目代码只在 ``core.models.reasoning_fields`` 认这两个字段；主对话模型沿用
AgentScope 自带的解析器，这里钉住它在锁定版本上同样两个字段都读。

回传：用哪个字段是端点的事实（经网关接入的 DeepSeek 输出 ``reasoning``，官方输出
``reasoning_content``），保存模型 / 启动补齐时探测写进 ``extra_config.reasoning_field``，
模型加载时交给格式化器，请求路径上不再判断。
"""

from __future__ import annotations

import json
from datetime import datetime
from types import SimpleNamespace

import httpx
import pytest
from agentscope.message import Msg, TextBlock, ThinkingBlock, ToolCallBlock
from openai.types.chat import ChatCompletion, ChatCompletionChunk, ChatCompletionMessage
from openai.types.chat.chat_completion import Choice
from openai.types.chat.chat_completion_chunk import Choice as ChunkChoice
from openai.types.chat.chat_completion_chunk import ChoiceDelta

from core.models import reasoning_fields
from core.models import repository as model_repository
from core.models.api_protocol_backfill import backfill_missing_reasoning_field
from core.models.chat_models import make_chat_model
from core.models.providers.openai_compat import OpenAICompatChatModel
from core.models.reasoning_fields import (
    autofill_reasoning_field,
    chat_reasoning,
    chat_reasoning_echo,
    chat_reasoning_text,
    probe_chat_reasoning_field,
)
from tests.db_support import share_factory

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


def test_nothing_to_read_on_none():
    assert chat_reasoning(None) == ("", "")


def _model(**kw) -> OpenAICompatChatModel:
    model = make_chat_model(
        model="m",
        temperature=0.6,
        max_tokens=256,
        timeout=60,
        base_url="http://example.invalid/v1",
        api_key="dummy",
        context_size=4096,
        provider="openai_compatible",
        api_protocol="chat_completions",
        **kw,
    )
    assert isinstance(model, OpenAICompatChatModel)
    return model


def _chunk(**delta) -> ChatCompletionChunk:
    return ChatCompletionChunk(
        id="c1",
        created=0,
        model="m",
        object="chat.completion.chunk",
        choices=[ChunkChoice(index=0, delta=ChoiceDelta(**delta), finish_reason=None)],
    )


class _Stream:
    def __init__(self, chunks):
        self._chunks = chunks

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def __aiter__(self):
        async def source():
            for chunk in self._chunks:
                yield chunk

        return source()


@pytest.mark.parametrize("field", ["reasoning_content", "reasoning"])
async def test_agentscope_parses_streamed_thinking_on_either_field(field):
    chunks = [_chunk(**{field: "先想"}), _chunk(**{field: "一下"}), _chunk(content="答案")]

    blocks = [
        block
        async for response in _model()._parse_stream_response(datetime.now(), _Stream(chunks))
        for block in response.content
    ]

    assert "".join(b.thinking for b in blocks if isinstance(b, ThinkingBlock)) == "先想一下"
    assert "".join(b.text for b in blocks if isinstance(b, TextBlock)) == "答案"


@pytest.mark.parametrize("field", ["reasoning_content", "reasoning"])
def test_agentscope_parses_non_streamed_thinking_on_either_field(field):
    message = ChatCompletionMessage(role="assistant", content="答案", **{field: "推理"})
    response = ChatCompletion(
        id="c1",
        created=0,
        model="m",
        object="chat.completion",
        choices=[Choice(index=0, message=message, finish_reason="stop")],
    )

    parsed = _model()._parse_completion_response(datetime.now(), response)

    assert [b.thinking for b in parsed.content if isinstance(b, ThinkingBlock)] == ["推理"]


# ── 回传 ─────────────────────────────────────────────────────────────────────


def test_echo_joins_thinking_under_the_given_field():
    blocks = [
        ThinkingBlock(type="thinking", thinking="甲"),
        TextBlock(type="text", text="答案"),
        ThinkingBlock(type="thinking", thinking="乙"),
    ]

    assert chat_reasoning_echo(blocks, "reasoning") == {"reasoning": "甲\n乙"}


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
def upstream(monkeypatch):
    state = {"status": 200, "body": b"", "requests": [], "down": False}

    def handler(request: httpx.Request) -> httpx.Response:
        if state["down"]:
            raise httpx.ConnectError("down")
        state["requests"].append(json.loads(request.content))
        return httpx.Response(state["status"], content=state["body"])

    real_client = httpx.AsyncClient

    def client(**kw):
        return real_client(transport=httpx.MockTransport(handler), **kw)

    monkeypatch.setattr(reasoning_fields.httpx, "AsyncClient", client)
    return state


async def _probe():
    return await probe_chat_reasoning_field(
        base_url="http://up.test/v1/", api_key="k", model_name="deepseek"
    )


@pytest.mark.parametrize("field", ["reasoning", "reasoning_content"])
async def test_probe_names_the_field_thinking_arrives_on(upstream, field):
    upstream["body"] = _sse({"role": "assistant"}, {field: "想"}, {"content": "2"})

    assert await _probe() == field
    request = upstream["requests"][0]
    assert request["stream"] is True
    assert request["chat_template_kwargs"] == {"enable_thinking": True}


async def test_probe_reports_no_thinking_when_the_answer_comes_first(upstream):
    upstream["body"] = _sse({"content": "2"}, {"reasoning": "后来的"})

    assert await _probe() == ""


async def test_probe_is_inconclusive_on_a_rejected_request(upstream):
    upstream["status"] = 401

    assert await _probe() is None


async def test_probe_is_inconclusive_when_unreachable(upstream):
    upstream["down"] = True

    assert await _probe() is None


async def _autofill(extra, provider="openai_compatible"):
    return await autofill_reasoning_field(
        provider=provider, base_url="http://up.test/v1", api_key="k", model_name="m", extra=extra
    )


async def test_autofill_records_the_field_for_a_chat_endpoint(upstream):
    upstream["body"] = _sse({"reasoning": "想"})
    extra = {"api_protocol": "chat_completions"}

    assert await _autofill(extra) is True
    assert extra["reasoning_field"] == "reasoning"


@pytest.mark.parametrize(
    "extra",
    [
        {"api_protocol": "chat_completions", "reasoning_field": "reasoning_content"},
        {"api_protocol": "responses"},
    ],
)
async def test_autofill_skips_recorded_and_responses_endpoints(upstream, extra):
    before = dict(extra)

    assert await _autofill(extra) is False
    assert extra == before
    assert upstream["requests"] == []


# ── 启动补齐 ─────────────────────────────────────────────────────────────────


def _provider(pid, **kw):
    return SimpleNamespace(
        provider_id=pid,
        provider_type="chat",
        is_active=True,
        provider="openai_compatible",
        model_name=f"model-{pid}",
        base_url="http://up.test/v1",
        api_key="k",
        extra_config=kw.get("extra_config", {"api_protocol": "chat_completions"}),
    )


@pytest.fixture
def backfill(monkeypatch):
    state = {"rows": [], "writes": [], "probed": [], "field": "reasoning"}

    class _Session:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    share_factory(monkeypatch, _Session)
    monkeypatch.setattr(model_repository, "list_providers", lambda db: state["rows"])
    monkeypatch.setattr(
        model_repository,
        "update_provider",
        lambda db, pid, **fields: state["writes"].append((pid, fields)),
    )

    async def _probe(*, base_url, api_key, model_name, timeout=15):
        state["probed"].append(model_name)
        return state["field"]

    monkeypatch.setattr(reasoning_fields, "probe_chat_reasoning_field", _probe)
    return state


async def test_backfill_records_the_field_for_chat_endpoints_only(backfill):
    backfill["rows"] = [
        _provider("chat"),
        _provider("responses", extra_config={"api_protocol": "responses"}),
        _provider("done", extra_config={"api_protocol": "chat_completions", "reasoning_field": ""}),
    ]

    assert await backfill_missing_reasoning_field() == 1
    assert backfill["probed"] == ["model-chat"]
    pid, fields = backfill["writes"][0]
    assert pid == "chat"
    assert fields["extra_config"]["reasoning_field"] == "reasoning"


async def test_backfill_writes_nothing_when_inconclusive(backfill):
    backfill["rows"] = [_provider("chat")]
    backfill["field"] = None

    assert await backfill_missing_reasoning_field() == 0
    assert backfill["writes"] == []
