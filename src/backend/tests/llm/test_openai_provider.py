"""Tests for OpenAI-compatible model providers."""

import pytest
from core.models.chat.factory import OpenAICompatChatModel, _resolve_role, make_chat_model
from core.models.chat.options import ChatModelOptions
from core.models.chat.responses import OpenAICompatResponsesModel
from core.models.config import ModelConfigService
from core.models.providers.registry import to_frontend_schema


def make_model(**kwargs):
    defaults = {
        "model": "test-model",
        "temperature": 0.0,
        "max_tokens": 32,
        "base_url": "http://model.test/api/v1",
        "api_key": "test-key",
        "stream": True,
        "context_size": 4096,
    }
    return make_chat_model(ChatModelOptions(**{**defaults, **kwargs}))


@pytest.mark.parametrize("provider,top_level", [("openai", "high"), ("openai_compatible", None)])
def test_reasoning_effort_is_top_level_only_for_openai(provider, top_level):
    model = make_model(provider=provider, reasoning_effort="high", api_protocol="chat_completions")

    assert model._extra_body.get("reasoning_effort") == top_level
    template = {"thinking": True, "reasoning_effort": "high"}
    assert model._extra_body["chat_template_kwargs"] == template


_AZURE = {
    "provider": "azure_openai",
    "base_url": "https://res.openai.azure.com",
    "provider_extra": {"api_version": "2024-06-01", "deployment": "gpt-4o"},
}


@pytest.mark.parametrize(
    "kwargs,expected",
    [
        # Responses is the default; chat completions is only for endpoints found to lack it.
        ({"provider": "openai_compatible", "api_protocol": None}, OpenAICompatResponsesModel),
        (
            {"provider": "openai_compatible", "api_protocol": "chat_completions"},
            OpenAICompatChatModel,
        ),
        # Azure addresses Responses per deployment, which the shared client cannot build.
        ({**_AZURE, "api_protocol": "responses"}, OpenAICompatChatModel),
    ],
)
def test_wire_protocol_selection(kwargs, expected):
    assert isinstance(make_model(**kwargs), expected)


def test_openai_is_offered_in_the_provider_form():
    row = next(row for row in to_frontend_schema() if row["id"] == "openai")
    assert row["label"] == "OpenAI / Codex" and "chat" in row["supports_types"]


def test_config_lookup_failure_does_not_mask_original_failure(monkeypatch):
    def unavailable():
        raise RuntimeError("configuration unavailable")

    monkeypatch.setattr(ModelConfigService, "get_instance", unavailable)
    assert _resolve_role("main_agent") is None
