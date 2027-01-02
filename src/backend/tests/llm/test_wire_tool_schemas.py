"""Provider-ready tool schemas are derived once per frozen surface, never in place."""

from __future__ import annotations

import copy
import json
from functools import partial

import httpx
import openai
import pytest
from agentscope.credential import OpenAICredential
from agentscope.message import Msg, TextBlock
from agentscope.model import (
    AnthropicChatModel,
    DashScopeChatModel,
    GeminiChatModel,
    OllamaChatModel,
    OpenAIChatModel,
    OpenAIResponseModel,
)
from agentscope.tool import ToolChoice

from core.models.providers.openai_compat import OpenAICompatChatModel, OpenAIWire
from core.models.chat.responses import OpenAICompatResponsesModel
from core.models.chat.tool_schemas import FrozenToolSchemas, slim_tool_schemas, wire_tools


def _schemas() -> list[dict]:
    return [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": "    Do the thing.\n\n        Example:\n            x",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "\n    The path."},
                        "limit": {
                            "anyOf": [{"type": "integer"}, {"type": "null"}],
                            "default": None,
                            "description": "    Max rows.",
                        },
                        "mode": {"$ref": "#/$defs/Mode"},
                    },
                    "required": ["path"],
                    "$defs": {"Mode": {"type": "string", "enum": ["a", "b"]}},
                },
            },
        }
        for name in ("read", "write")
    ]


def test_slimming_collapses_nullable_and_cleans_descriptions_without_touching_input():
    source = _schemas()
    before = copy.deepcopy(source)
    slim = slim_tool_schemas(source)

    assert source == before
    fn = slim[0]["function"]
    assert fn["description"] == "Do the thing.\n\nExample:\n    x"
    assert fn["parameters"]["properties"]["path"]["description"] == "The path."
    limit = fn["parameters"]["properties"]["limit"]
    assert "anyOf" not in limit and limit["type"] == "integer" and limit["default"] is None


def _model(cls, sdk_model, http_client=None):  # noqa: ANN001, ANN202
    wire = OpenAIWire(
        credential=OpenAICredential(api_key="k", base_url="http://model.test/v1"),
        model="m",
        stream=False,
        http_client=http_client or httpx.AsyncClient(),
        context_size=8192,
    )
    return cls(wire, parameters=sdk_model.Parameters())


_chat_model = partial(_model, OpenAICompatChatModel, OpenAIChatModel)
_responses_model = partial(_model, OpenAICompatResponsesModel, OpenAIResponseModel)
both_wires = pytest.mark.parametrize("make", [_chat_model, _responses_model], ids=["chat", "responses"])


@both_wires
@pytest.mark.parametrize(
    "choice",
    [
        None,
        ToolChoice(mode="auto"),
        ToolChoice(mode="required"),
        ToolChoice(mode="read"),
        ToolChoice(mode="auto", tools=["read"]),
        ToolChoice(mode="write", tools=["write"]),
    ],
)
def test_wire_form_is_derived_once_per_frozen_surface_and_equals_formatting_every_call(make, choice):
    model, surface = make(), FrozenToolSchemas(_schemas())
    expected_tools, expected_choice = model._format_tools(_schemas(), choice)

    first, second = (wire_tools(model, surface, choice) for _ in range(2))

    assert first == second == (slim_tool_schemas(expected_tools), expected_choice)
    assert second[0] is first[0]
    # A plain list may still change, so it is never memoized.
    plain = _schemas()
    assert wire_tools(model, plain, choice)[0] is not wire_tools(model, plain, choice)[0]


@both_wires
def test_unknown_tool_choice_is_still_rejected_on_a_frozen_surface(make):
    model, surface = make(), FrozenToolSchemas(_schemas())
    wire_tools(model, surface, None)
    with pytest.raises(ValueError):
        wire_tools(model, surface, ToolChoice(mode="missing"))


@pytest.mark.parametrize(
    "cls",
    [
        OpenAIChatModel,
        OpenAIResponseModel,
        AnthropicChatModel,
        GeminiChatModel,
        DashScopeChatModel,
        OllamaChatModel,
    ],
)
@pytest.mark.parametrize(
    "choice",
    [None, ToolChoice(mode="auto"), ToolChoice(mode="read"), ToolChoice(mode="auto", tools=["read"])],
)
def test_shared_surface_value_survives_every_provider_formatter(cls, choice):
    """The surface hands one list to every request; no formatter may edit it."""
    surface = FrozenToolSchemas(_schemas())
    before = json.dumps(surface, sort_keys=True)
    model = object.__new__(cls)
    formatted, _ = cls._format_tools(model, surface, choice)
    if formatted:
        slim_tool_schemas(formatted)
    assert json.dumps(surface, sort_keys=True) == before


@pytest.mark.asyncio
@both_wires
async def test_one_sdk_client_per_model_bound_to_the_shared_transport(make):
    seen = []

    def handle(request):  # noqa: ANN001, ANN202
        seen.append(json.loads(request.content))
        return httpx.Response(400, json={"error": {"message": "stop"}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as transport:
        model = make(transport)
        client = model.client
        assert client._client is transport
        with pytest.raises(openai.BadRequestError):
            await model._call_api(
                "m",
                [Msg(name="u", role="user", content=[TextBlock(text="hi")])],
                tools=FrozenToolSchemas(_schemas()),
            )
        assert model.client is client
    names = [tool.get("name") or tool["function"]["name"] for tool in seen[0]["tools"]]
    assert names == ["read", "write"]
