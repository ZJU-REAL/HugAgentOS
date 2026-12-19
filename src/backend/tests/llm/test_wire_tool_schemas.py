"""Provider-ready tool schemas are derived once per frozen surface, never in place."""

from __future__ import annotations

import copy
import json

import httpx
import pytest
from agentscope.credential import OpenAICredential
from agentscope.message import Msg, TextBlock
from agentscope.model import OpenAIChatModel, OpenAIResponseModel
from agentscope.tool import ToolChoice

from core.models import tool_schemas
from core.models.providers.openai_compat import OpenAICompatChatModel
from core.models.responses import OpenAICompatResponsesModel
from core.models.tool_schemas import FrozenToolSchemas, slim_tool_schemas, wire_tools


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


def _chat_model(http_client=None) -> OpenAICompatChatModel:  # noqa: ANN001
    return OpenAICompatChatModel(
        credential=OpenAICredential(api_key="k", base_url="http://model.test/v1"),
        model="m",
        parameters=OpenAIChatModel.Parameters(),
        stream=False,
        http_client=http_client or httpx.AsyncClient(),
        context_size=8192,
    )


def _responses_model(http_client=None) -> OpenAICompatResponsesModel:  # noqa: ANN001
    return OpenAICompatResponsesModel(
        credential=OpenAICredential(api_key="k", base_url="http://model.test/v1"),
        model="m",
        parameters=OpenAIResponseModel.Parameters(),
        stream=False,
        http_client=http_client or httpx.AsyncClient(),
        context_size=8192,
    )


@pytest.mark.parametrize("make", [_chat_model, _responses_model])
def test_wire_form_is_formatted_and_slimmed_once_per_frozen_surface(monkeypatch, make):
    model = make()
    calls = []
    formats = []
    real = tool_schemas.slim_tool_schemas
    monkeypatch.setattr(tool_schemas, "slim_tool_schemas", lambda t: calls.append(1) or real(t))
    real_format = model._format_tools
    monkeypatch.setattr(model, "_format_tools", lambda t, c: formats.append(t) or real_format(t, c))

    surface = FrozenToolSchemas(_schemas())
    first = None
    for _ in range(5):
        wire, _choice = wire_tools(model, surface, None)
        first = first or wire
        assert wire is first
    assert calls == [1]
    assert [t for t in formats if t] == [surface]
    assert wire == real(real_format(_schemas(), None)[0])

    # A tool-choice filter is a different wire form; a plain list is never memoized.
    choice = ToolChoice(mode="auto", tools=["read"])
    filtered, _ = wire_tools(model, surface, choice)
    assert wire_tools(model, surface, choice)[0] is filtered
    plain = _schemas()
    wire_tools(model, plain, None)
    wire_tools(model, plain, None)
    assert len(calls) == 4


@pytest.mark.parametrize("make", [_chat_model, _responses_model])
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
def test_memoized_wire_form_equals_formatting_every_call(make, choice):
    model = make()
    surface = FrozenToolSchemas(_schemas())
    expected_tools, expected_choice = model._format_tools(_schemas(), choice)
    for _ in range(2):
        tools, formatted_choice = wire_tools(model, surface, choice)
        assert tools == real_slim(expected_tools)
        assert formatted_choice == expected_choice


@pytest.mark.parametrize("make", [_chat_model, _responses_model])
def test_unknown_tool_choice_is_still_rejected_on_a_frozen_surface(make):
    model = make()
    surface = FrozenToolSchemas(_schemas())
    wire_tools(model, surface, None)
    with pytest.raises(ValueError):
        model._format_tools(_schemas(), ToolChoice(mode="missing"))
    with pytest.raises(ValueError):
        wire_tools(model, surface, ToolChoice(mode="missing"))


real_slim = slim_tool_schemas


def _upstream_formatters():
    import agentscope.model as models

    for name in (
        "OpenAIChatModel",
        "OpenAIResponseModel",
        "AnthropicChatModel",
        "GeminiChatModel",
        "DashScopeChatModel",
        "OllamaChatModel",
    ):
        cls = getattr(models, name, None)
        if cls is not None:
            yield pytest.param(cls, id=name)


@pytest.mark.parametrize("cls", list(_upstream_formatters()))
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
@pytest.mark.parametrize("make", [_chat_model, _responses_model])
async def test_one_sdk_client_per_model_bound_to_the_shared_transport(monkeypatch, make):
    import openai

    built = []
    real = openai.AsyncClient

    class Counting(real):  # type: ignore[misc, valid-type]
        def __init__(self, *args, **kwargs):  # noqa: ANN002, ANN003
            built.append(kwargs.get("http_client"))
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(openai, "AsyncClient", Counting)
    seen = []

    def handle(request):  # noqa: ANN001, ANN202
        seen.append(json.loads(request.content))
        return httpx.Response(400, json={"error": {"message": "stop"}})

    transport = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    model = make(transport)
    assert built == [transport]
    with pytest.raises(openai.BadRequestError):
        await model._call_api(
            "m",
            [Msg(name="u", role="user", content=[TextBlock(text="hi")])],
            tools=FrozenToolSchemas(_schemas()),
        )
    assert built == [transport]
    assert [tool.get("name") or tool["function"]["name"] for tool in seen[0]["tools"]] == [
        "read",
        "write",
    ]
    await transport.aclose()


@pytest.mark.asyncio
async def test_request_log_does_not_reserialize_the_history_at_info(monkeypatch, caplog):
    """The INFO wire line reports sizes it already has; the history is dumped only at DEBUG."""
    import logging

    from core.models.providers import openai_compat

    dumped = []
    real_dumps = json.dumps

    def counting(obj, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN202
        dumped.append(obj)
        return real_dumps(obj, *args, **kwargs)

    def handle(request):  # noqa: ANN001, ANN202
        return httpx.Response(400, json={"error": {"message": "stop"}})

    transport = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    model = _chat_model(transport)
    formatted = await model.formatter.format([Msg(name="u", role="user", content=[TextBlock(text="hi")])])
    monkeypatch.setattr(json, "dumps", counting)
    caplog.set_level(logging.INFO, logger=openai_compat.logger.name)
    import openai

    with pytest.raises(openai.BadRequestError):
        await model._call_api(
            "m",
            [Msg(name="u", role="user", content=[TextBlock(text="hi")])],
            tools=FrozenToolSchemas(_schemas()),
        )
    await transport.aclose()

    assert any("[wire] OUT" in record.getMessage() for record in caplog.records)
    assert formatted not in dumped  # the formatted history was never serialized for the log
