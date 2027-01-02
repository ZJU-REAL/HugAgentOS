"""Configured endpoint windows must survive model construction and compaction."""

import asyncio
from types import SimpleNamespace

from core.chat.compaction import post_turn as compaction
from core.models.chat import factory as chat_models
from core.models.config import ResolvedModelConfig


def test_model_builder_uses_selected_provider_window(monkeypatch):
    calls = []
    monkeypatch.setattr(
        chat_models, "make_chat_model", lambda options: calls.append(options) or SimpleNamespace()
    )
    cfg = ResolvedModelConfig(
        base_url="https://example.invalid",
        api_key="fake",
        model_name="shared-model",
        context_length=36000,
        provider_id="resolved-provider",
    )
    model = chat_models.build_model_for_mode(cfg, mode="fast")
    assert model.resolved_model_provider_id == "resolved-provider"
    assert calls[0].context_size == 36000


def test_background_compaction_uses_the_frozen_window_not_a_same_name_provider(monkeypatch):
    observed = []
    monkeypatch.setattr(compaction, "resolve_model_context_window", lambda name: 128000)
    monkeypatch.setattr(compaction, "resolve_trigger_ratio", lambda: 0.82)

    async def compact(chat_id, **kwargs):
        observed.append(kwargs)
        return True

    monkeypatch.setattr(compaction, "run_post_turn_compaction", compact)

    async def run():
        budget_inputs = {"context_window": 36000}
        assert compaction.should_schedule(
            model_name="shared-model", usage={"context_tokens": 40000}, budget_inputs=budget_inputs
        )
        compaction.spawn_prewarm(
            run_id="run",
            chat_id="audit",
            model_name="shared-model",
            message_id="message",
            budget_inputs=budget_inputs,
        )
        await asyncio.sleep(0)

    asyncio.run(run())
    assert observed[0]["token_limit"] == 29520
    assert observed[0]["budget_inputs"]["context_window"] == 36000
