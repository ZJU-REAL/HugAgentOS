"""Build configured chat models without creating instances at import time."""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import Any, Optional

from agentscope.credential import OpenAICredential
from agentscope.model import ChatModelBase, OpenAIChatModel, OpenAIResponseModel
from core.models import context_window
from core.models.chat.options import ChatModelOptions
from core.models.chat.responses import OpenAICompatResponsesModel
from core.models.config import ModelConfigService
from core.models.http_clients import pooled_client
from core.models.probing.thinking_off import control_for_model
from core.models.providers.openai_compat import (
    OpenAICompatChatModel,
    OpenAIWire,
    ReasoningEchoChatFormatter,
)
from core.models.providers.registry import ProviderSpec, get_spec, wants_responses
from core.models.providers.vendor_models import LiteLLMChatModel, build_native_model
from core.models.thinking.reasoning_effort import resolve_reasoning_effort
from core.models.thinking.thinking_off import (
    control_or_unsettled,
    template_kwargs_on,
    uses_prompt_switch,
    wire_fields,
)
from prompts.prompt_config import ModelConfig

logger = logging.getLogger(__name__)


def _thinking_body(options: ChatModelOptions, *, responses: bool) -> dict[str, Any]:
    """Request fields that turn thinking on, or off with the endpoint's probed control.

    An unsettled control (or a caller without a model row) sends the template switch every
    endpoint received before controls were probed. Thinking on keeps the chat line's mechanism
    on both protocols: vLLM-style servers read chat_template_kwargs on either.
    """
    if options.disable_thinking:
        control = options.thinking_off or control_or_unsettled(None, "")
        return wire_fields(control, responses=responses)
    return {"chat_template_kwargs": template_kwargs_on(options.reasoning_effort)}


def _openai_wire(
    spec: ProviderSpec, options: ChatModelOptions, model: str, extra_body: dict[str, Any]
) -> OpenAIWire:
    control = options.thinking_off
    return OpenAIWire(
        credential=OpenAICredential(
            api_key=options.api_key or "DUMMY",
            base_url=options.base_url or "https://api.openai.com/v1",
        ),
        model=model or "dummy-model",
        stream=options.stream,
        http_client=pooled_client(options.api_key, options.base_url),
        context_size=options.context_size,
        provider_id=spec.id,
        extra_body=extra_body,
        thinking_off_prompt=options.disable_thinking
        and bool(control)
        and uses_prompt_switch(control),
    )


def _openai_chat_model(spec: ProviderSpec, options: ChatModelOptions) -> OpenAICompatChatModel:
    model, azure = options.model, None
    if spec.id == "azure_openai":
        azure = {"api_version": options.provider_extra.get("api_version", "")}
        model = options.provider_extra.get("deployment") or model

    effort = options.reasoning_effort
    extra_body = _thinking_body(options, responses=False)
    if effort is not None:
        if options.reasoning_effort_is_wire:
            extra_body["chat_template_kwargs"] = {"thinking": True, "reasoning_effort": effort}
        if spec.reasoning_effort_top_level:
            # OpenAI Responses-backed Chat Completions gateways expose reasoning only when the
            # effort is at the request root. The nested switch stays for template controls.
            extra_body["reasoning_effort"] = effort
    return OpenAICompatChatModel(
        _openai_wire(spec, options, model, extra_body),
        parameters=OpenAIChatModel.Parameters(
            temperature=options.temperature, max_tokens=options.max_tokens
        ),
        azure=azure,
        reasoning_field=options.reasoning_field,
    )


def _openai_responses_model(
    spec: ProviderSpec, options: ChatModelOptions
) -> OpenAICompatResponsesModel:
    """The Responses-protocol twin of :func:`_openai_chat_model`."""
    return OpenAICompatResponsesModel(
        _openai_wire(spec, options, options.model, _thinking_body(options, responses=True)),
        # The effort deliberately stays out of Parameters: that field is a strict enum of the
        # API's own vocabulary, and a product level outside it ("max") would fail validation.
        # The model decides for itself which values the wire accepts.
        parameters=OpenAIResponseModel.Parameters(
            temperature=options.temperature, max_tokens=options.max_tokens
        ),
        reasoning_effort=options.reasoning_effort,
        reasoning_effort_is_wire=options.reasoning_effort_is_wire,
    )


def make_chat_model(options: ChatModelOptions) -> ChatModelBase:
    """Construct a ChatModel dispatched by provider (AgentScope 2.0).

    An unknown or empty provider falls back to openai_compatible (existing data relies on it).

    The context size (the model's real window; AS2 compaction trigger threshold =
    trigger_ratio × context_size) has **no default fallback**: when not given, the configured
    context_length is resolved by model name, and a ``ValueError`` is raised if none is
    configured.
    """
    window = options.context_size
    if not window or window <= 0:
        window = context_window.resolve_model_context_window(options.model)
    options = replace(options, context_size=window)

    spec = get_spec(options.provider)
    if spec.engine == "native":
        return build_native_model(spec, options)
    if spec.engine == "litellm":
        return LiteLLMChatModel(spec, options, http_client=pooled_client())
    # engine == "openai" (incl. azure_openai and all OpenAI-compatible vendor presets)
    if wants_responses(spec, options.api_protocol):
        return _openai_responses_model(spec, options)
    return _openai_chat_model(spec, options)


def _resolve_role(role_key: str):
    """The model configured for a role, or None when there is none or it cannot be read."""
    try:
        return ModelConfigService.get_instance().resolve(role_key)
    except Exception as exc:
        logger.warning("ModelConfigService unavailable for role '%s': %s", role_key, exc)
        return None


def _dummy_model(cfg: ModelConfig, **choices: Any) -> ChatModelBase:
    """Placeholder for a deployment without a configured model: constructs, errors on invocation.

    ``context_size`` takes part in no computation; it is explicit because resolving the real
    window by model name would inevitably fail.
    """
    return make_chat_model(
        ChatModelOptions(
            model="dummy-model",
            temperature=cfg.temperature,
            max_tokens=cfg.max_tokens,
            base_url="",
            api_key="",
            context_size=4096,
            **choices,
        )
    )


def build_model_for_mode(
    resolved, *, mode: Optional[str] = None, stream: bool = True
) -> ChatModelBase:
    """Build one chat model from a resolved provider config for a chat mode.

    The single place that does so: the primary endpoint and every failover candidate are
    built the same way.
    """
    disable_thinking = mode in ("fast", "turbo")
    model = make_chat_model(
        ChatModelOptions.from_resolved(
            resolved,
            stream=stream,
            context_size=resolved.context_length or None,
            disable_thinking=disable_thinking,
            thinking_off=control_for_model(resolved) if disable_thinking else None,
            reasoning_effort=resolve_reasoning_effort(resolved.extra, mode),
        )
    )
    model.resolved_model_provider_id = resolved.provider_id
    return model


def get_default_model(
    cfg: ModelConfig | None = None,
    disable_thinking: bool = False,
    reasoning_effort: str | int | None = None,
    stream: bool = False,
) -> ChatModelBase:
    if resolved := _resolve_role("main_agent"):
        return build_model_for_mode(
            resolved, mode="fast" if disable_thinking else reasoning_effort, stream=stream
        )
    return _dummy_model(
        cfg or ModelConfig(),
        disable_thinking=disable_thinking,
        reasoning_effort=reasoning_effort,
        stream=stream,
    )


def get_summarize_model(
    cfg: ModelConfig | None = None, *, disable_thinking: bool = False
) -> ChatModelBase:
    if resolved := _resolve_role("summarizer"):
        return make_chat_model(
            ChatModelOptions.from_resolved(
                resolved,
                disable_thinking=disable_thinking,
                thinking_off=control_for_model(resolved) if disable_thinking else None,
            )
        )
    return _dummy_model(cfg or ModelConfig(), disable_thinking=disable_thinking)


__all__ = [
    "OpenAICompatChatModel",
    "ReasoningEchoChatFormatter",
    "build_model_for_mode",
    "get_default_model",
    "get_summarize_model",
    "make_chat_model",
]
