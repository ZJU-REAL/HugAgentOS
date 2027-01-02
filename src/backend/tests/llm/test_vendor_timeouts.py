"""Vendor request and stream-read contracts without paid API calls."""

import asyncio
import sys
from types import SimpleNamespace

import httpx
import pytest
from agentscope.message import UserMsg
from agentscope.model import (
    AnthropicChatModel,
    DashScopeChatModel,
    GeminiChatModel,
    OllamaChatModel,
)
from openai.types.chat import ChatCompletionChunk

from core.models.chat import factory as chat_models
from core.models.chat.options import ChatModelOptions
from core.models.http_clients import pooled_client
from core.models.providers.registry import get_spec
from core.models.providers.vendor_models import LiteLLMChatModel, build_native_model


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "vendor,base",
    [
        ("anthropic", AnthropicChatModel),
        ("gemini", GeminiChatModel),
        ("dashscope", DashScopeChatModel),
        ("ollama", OllamaChatModel),
    ],
)
@pytest.mark.parametrize("stage", ["headers", "stream"])
async def test_native_vendor_honors_configured_timeout(monkeypatch, vendor, base, stage):
    closed = []

    async def call(self, *args, **kwargs):
        if stage == "headers":
            await asyncio.Event().wait()

        async def stream():
            try:
                yield "first"
                await asyncio.Event().wait()
            finally:
                closed.append(True)

        return stream()

    monkeypatch.setattr(base, "_call_api", call)
    model = build_native_model(
        get_spec(vendor),
        ChatModelOptions(
            model="test",
            temperature=0.2,
            max_tokens=30,
            base_url="http://example.invalid",
            api_key="test",
            context_size=8192,
            stream=True,
            timeout=0.02,
        ),
    )
    with pytest.raises(TimeoutError):
        response = await model._call_api("test", [])
        assert await anext(response) == "first"
        await anext(response)
    if stage == "stream":
        assert closed == [True]


class _VendorStream:
    closed = False

    async def __aiter__(self):
        for delta, finish in (({"role": "assistant", "content": "vendor-ok"}, None), ({}, "stop")):
            yield ChatCompletionChunk.model_validate(
                {
                    "id": "litellm-stream",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": "vendor-probe",
                    "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
                }
            )

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        self.closed = True


@pytest.mark.asyncio
async def test_litellm_streams_through_the_native_parser_with_its_own_timeout(monkeypatch):
    calls, stream = [], _VendorStream()

    async def completion(**kwargs):
        calls.append(kwargs)
        return stream

    monkeypatch.setitem(sys.modules, "litellm", SimpleNamespace(acompletion=completion))
    model = LiteLLMChatModel(
        get_spec("bedrock"),
        ChatModelOptions(
            model="vendor-probe",
            temperature=0.2,
            max_tokens=30,
            timeout=7,
            base_url="",
            api_key="",
            context_size=8192,
            stream=True,
        ),
        http_client=httpx.AsyncClient(),
    )
    response = await model._call_api("vendor-probe", [UserMsg(name="user", content="hello")])
    chunks = [chunk async for chunk in response]
    sent = calls[0]
    assert (sent["stream"], sent["model"], sent["timeout"]) == (True, "bedrock/vendor-probe", 7)
    assert any("vendor-ok" in str(chunk.content) for chunk in chunks)
    assert chunks[-1].finished_reason.value == "completed"
    assert stream.closed


@pytest.mark.asyncio
async def test_litellm_models_share_the_pooled_transport(monkeypatch):
    """The OpenAI client LiteLLM models never use must not open a pool per instance."""
    monkeypatch.setattr(
        "core.models.context_window.resolve_model_context_window", lambda model: 8192
    )
    common = {"temperature": 0.2, "max_tokens": 30, "timeout": 7, "base_url": "", "api_key": ""}
    models = [
        chat_models.make_chat_model(
            ChatModelOptions(model=name, provider="bedrock", stream=True, **common)
        )
        for name in ("a", "b")
    ]
    shared = pooled_client()
    assert [model.client._client for model in models] == [shared, shared]
