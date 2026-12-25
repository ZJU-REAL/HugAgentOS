"""Messages and tools bypass the SDK's typed rebuild; the request on the wire is the same."""

import json

import httpx
import pytest
from core.models.providers.openai_compat import _untyped_body
from openai import AsyncOpenAI

_TOOLS = [
    {
        "type": "function",
        "function": {"name": "查", "parameters": {"type": "object", "properties": {}}},
    }
]
_MESSAGES = [
    {"role": "system", "content": "s"},
    {
        "role": "user",
        "content": [
            {"type": "text", "text": "看图"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
        ],
    },
    {
        "role": "assistant",
        "content": None,
        "reasoning_content": "想",
        "tool_calls": [
            {"id": "c", "type": "function", "function": {"name": "查", "arguments": "{}"}}
        ],
    },
    {"role": "tool", "tool_call_id": "c", "name": "查", "content": "结果"},
]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "params",
    [
        {},
        {"tools": _TOOLS, "tool_choice": "auto", "parallel_tool_calls": False, "max_tokens": 5},
        {"tools": _TOOLS, "extra_body": {"enable_thinking": False, "nested": {"a": [1]}}},
    ],
)
async def test_the_request_is_the_one_the_sdk_would_send(params):
    sent = []

    def handler(request):
        sent.append((request.url.path, json.loads(request.content)))
        return httpx.Response(
            200,
            json={
                "id": "x",
                "object": "chat.completion",
                "created": 1,
                "model": "m",
                "choices": [],
            },
        )

    transport = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = AsyncOpenAI(api_key="t", base_url="http://model/v1", http_client=transport)
    given = json.dumps([_MESSAGES, params], sort_keys=True)
    for create in (client.chat.completions.create, _untyped_body(client.chat.completions.create)):
        await create(model="m", messages=_MESSAGES, stream=False, **params)
    assert sent[0] == sent[1]
    assert sent[1][1]["messages"] == _MESSAGES
    assert json.dumps([_MESSAGES, params], sort_keys=True) == given
