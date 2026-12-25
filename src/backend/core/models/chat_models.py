"""Build configured chat models without creating instances at import time."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from typing import Any, Optional

import httpx
from agentscope.credential import OpenAICredential
from agentscope.model import ChatModelBase, OpenAIChatModel, OpenAIResponseModel
from core.models.providers.openai_compat import OpenAICompatChatModel, ReasoningEchoChatFormatter, _build_chat_template_kwargs
from core.models.providers.registry import get_spec
from core.models.providers.vendor_models import build_litellm_model, build_native_model
from prompts.prompt_config import ModelConfig

logger = logging.getLogger(__name__)

# httpx clients are shared per event loop and timeout. A model instance is built fresh on
# every chat turn; a client per instance meant a TCP handshake to the gateway on every
# turn's critical path (measured ~0.7-1.4s through a local TUN proxy) and, as it was never
# closed, sockets that grew monotonically. The loop is part of the key because
# pytest-asyncio runs each test on its own loop and would inherit a pool bound to a closed one.

# Enough idle sockets for concurrent runs (main agent + subagents + memory extraction all
# talk to the same gateway) without pinning connections open forever.
_POOL_LIMITS = httpx.Limits(
    max_connections=int(os.getenv("LLM_HTTP_MAX_CONNECTIONS", "100")),
    max_keepalive_connections=int(os.getenv("LLM_HTTP_MAX_KEEPALIVE", "40")),
    keepalive_expiry=float(os.getenv("LLM_HTTP_KEEPALIVE_EXPIRY_S", "300")),
)


async def close_loop_http_clients() -> None:
    """Release clients owned by a child loop before that loop is closed."""
    import asyncio

    loop_id = id(asyncio.get_running_loop())
    clients = process_state().HTTP_CLIENTS
    for key in [k for k in list(clients) if k[0] == loop_id]:
        await clients.pop(key).aclose()


def _make_http_client(
    timeout: int, *, desktop_reference: str = "", base_url: str = ""
) -> httpx.AsyncClient:
    import asyncio

    from core.config.local_mode import install_local_network_tuning

    # The gateway culls idle connections well inside a person's typing pause, so the next
    # message re-resolves: the largest cost of the turn on a device with a slow resolver.
    # No-op unless this process is the desktop local backend.
    install_local_network_tuning()

    base_t = float(timeout) if timeout else 600.0
    try:
        loop_key = id(asyncio.get_running_loop())
    except RuntimeError:
        # Sync construction in scripts/tests: not cached, as the driving loop is unknown.
        loop_key = 0

    hooks = {}
    identity = ""
    if desktop_reference:
        from core.harness.registry.execution_identity import state_fingerprint as _state_fingerprint
        from core.harness.registry.model_credentials import request_hook

        hook, captured = request_hook(desktop_reference, base_url)
        identity = (desktop_reference, base_url, _state_fingerprint(captured))
        hooks = {"request": [hook]}
    key = (loop_key, base_t, identity)
    client = process_state().HTTP_CLIENTS.get(key)
    if client is not None and not client.is_closed:
        return client

    client = httpx.AsyncClient(
        timeout=httpx.Timeout(base_t),
        limits=_POOL_LIMITS,
        event_hooks=hooks,
    )
    if loop_key:
        process_state().HTTP_CLIENTS[key] = client
    return client


def _openai_wire_kwargs(
    spec,
    *,
    model: str,
    timeout: int,
    base_url: str,
    api_key: str,
    disable_thinking: bool,
    stream: bool,
    context_size: int,
    thinking_off: Optional[str],
) -> dict[str, Any]:
    """Constructor arguments the Chat Completions and Responses models share."""
    return {
        "credential": OpenAICredential(
            api_key=api_key or "DUMMY",
            base_url=base_url or "https://api.openai.com/v1",
        ),
        "model": model or "dummy-model",
        "stream": stream,
        "http_client": _make_http_client(
            timeout,
            desktop_reference=(api_key if api_key.startswith("desktop-capability:") else ""),
            base_url=base_url,
        ),
        "context_size": context_size,
        "provider_id": spec.id,
        "thinking_off_prompt": disable_thinking and _prompt_switch(thinking_off),
    }


def _make_openai_compatible(
    spec,
    *,
    model: str,
    temperature: float,
    max_tokens: Optional[int],
    provider_extra: dict,
    disable_thinking: bool,
    reasoning_effort: str | int | None,
    reasoning_effort_is_wire: bool,
    reasoning_field: str,
    thinking_off: Optional[str],
    **wire: Any,
) -> OpenAICompatChatModel:
    azure: dict | None = None
    if spec.id == "azure_openai":
        azure = {"api_version": provider_extra.get("api_version", "")}
        model = provider_extra.get("deployment") or model

    if disable_thinking:
        extra_body: dict[str, Any] = _thinking_off_body(thinking_off, responses=False)
    else:
        extra_body = {
            "chat_template_kwargs": _build_chat_template_kwargs(reasoning_effort=reasoning_effort)
        }
    if reasoning_effort_is_wire and reasoning_effort is not None:
        extra_body["chat_template_kwargs"] = {
            "thinking": True,
            "reasoning_effort": reasoning_effort,
        }
    if spec.reasoning_effort_top_level and reasoning_effort is not None:
        # OpenAI Responses-backed Chat Completions gateways expose reasoning only when the
        # effort is at the request root. The nested switch stays for template controls.
        extra_body["reasoning_effort"] = reasoning_effort
    return OpenAICompatChatModel(
        parameters=OpenAIChatModel.Parameters(temperature=temperature, max_tokens=max_tokens),
        extra_body=extra_body,
        azure=azure,
        reasoning_field=reasoning_field,
        **_openai_wire_kwargs(
            spec, model=model, disable_thinking=disable_thinking, thinking_off=thinking_off, **wire
        ),
    )


def _thinking_off_body(control: Optional[str], *, responses: bool) -> dict[str, Any]:
    """Request fields that turn thinking off with the endpoint's probed control.

    ``None`` (the control is not settled, or the caller has no model row) sends the
    template switch every endpoint received before controls were probed.
    """
    from core.models.thinking_off import control_or_unsettled, wire_fields

    return wire_fields(control or control_or_unsettled(None, ""), responses=responses)


def _prompt_switch(control: Optional[str]) -> bool:
    from core.models.thinking_off import uses_prompt_switch

    return bool(control) and uses_prompt_switch(control)


def wants_responses(spec, api_protocol: Optional[str]) -> bool:
    """Whether this endpoint should be driven over ``/responses``.

    Public because the desktop model gateway has to route to the *same* path
    this module will call. When the two disagreed, every Responses-protocol
    model was proxied to ``/chat/completions`` and came back 404.

    Responses is the default: it carries reasoning as a first-class item, so a thinking
    model's own reasoning can be handed back verbatim. Chat Completions is used only where
    ``protocol_probe`` found at configuration time that the endpoint does not route
    ``/responses`` (``extra_config.api_protocol``), never guessed from the vendor name.
    """
    from core.models.constants import PROTOCOL_CHAT

    return spec.speaks_responses and (api_protocol or "").strip().lower() != PROTOCOL_CHAT


def _make_openai_responses(
    spec,
    *,
    temperature: float,
    max_tokens: Optional[int],
    disable_thinking: bool,
    reasoning_effort: str | int | None,
    reasoning_effort_is_wire: bool,
    thinking_off: Optional[str],
    **wire: Any,
):
    """Build the Responses-protocol twin of ``_make_openai_compatible``."""
    from core.models.responses import OpenAICompatResponsesModel

    # Thinking on keeps the chat line's mechanism: vLLM-style servers read
    # chat_template_kwargs on both protocols.
    if disable_thinking:
        extra_body: dict[str, Any] = _thinking_off_body(thinking_off, responses=True)
    else:
        extra_body = {
            "chat_template_kwargs": _build_chat_template_kwargs(reasoning_effort=reasoning_effort)
        }
    return OpenAICompatResponsesModel(
        # The effort deliberately stays out of Parameters: that field is a strict enum of the
        # API's own vocabulary, and a product level outside it ("max") would fail validation.
        # The model decides for itself which values the wire accepts.
        parameters=OpenAIResponseModel.Parameters(temperature=temperature, max_tokens=max_tokens),
        extra_body=extra_body,
        reasoning_effort=reasoning_effort,
        reasoning_effort_is_wire=reasoning_effort_is_wire,
        **_openai_wire_kwargs(
            spec, disable_thinking=disable_thinking, thinking_off=thinking_off, **wire
        ),
    )


def make_chat_model(
    *,
    model: str,
    temperature: float,
    max_tokens: Optional[int],
    timeout: int,
    base_url: str,
    api_key: str,
    provider: str = "openai_compatible",
    provider_extra: Optional[dict] = None,
    disable_thinking: bool = False,
    reasoning_effort: str | int | None = None,
    stream: bool = False,
    context_size: Optional[int] = None,
    api_protocol: Optional[str] = None,
    reasoning_effort_is_wire: bool = False,
    reasoning_field: str = "",
    thinking_off: Optional[str] = None,
) -> ChatModelBase:
    """Construct a ChatModel dispatched by provider (AgentScope 2.0).

    ``disable_thinking`` is the caller's intent; ``thinking_off`` is how this endpoint turns
    thinking off (``extra_config.thinking_off``, see :mod:`core.models.thinking_off`).

    An unknown or empty provider falls back to openai_compatible (existing data relies on it).

    ``context_size`` (the model's real context window; AS2 compaction trigger threshold =
    trigger_ratio × context_size) has **no default fallback**: when not passed, the
    configured context_length is resolved by model name, and a ``ValueError`` is raised if
    none is configured.
    """
    # Keep legacy provider/agent settings from restoring shorter stream timeouts.
    timeout = 600
    provider_extra = provider_extra or {}
    spec = get_spec(provider)

    if not context_size or context_size <= 0:
        from core.models.context_window import resolve_model_context_window

        context_size = resolve_model_context_window(model)

    common: dict[str, Any] = {
        "model": model,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "timeout": timeout,
        "context_size": context_size,
        "stream": stream,
    }
    if spec.engine == "native":
        return build_native_model(spec, base_url=base_url, api_key=api_key, **common)
    if spec.engine == "litellm":
        return build_litellm_model(
            spec,
            provider_extra=provider_extra,
            http_client=_make_http_client(timeout),
            **common,
        )
    # engine == "openai" (incl. azure_openai and all OpenAI-compatible vendor presets)
    common.update(
        base_url=base_url,
        api_key=api_key,
        disable_thinking=disable_thinking,
        reasoning_effort=reasoning_effort,
        reasoning_effort_is_wire=reasoning_effort_is_wire,
        thinking_off=thinking_off,
    )
    if wants_responses(spec, api_protocol):
        return _make_openai_responses(spec, **common)
    return _make_openai_compatible(
        spec, provider_extra=provider_extra, reasoning_field=reasoning_field, **common
    )


def _resolve_or_dummy(role_key: str):
    """Resolve config from DB, return None if not available."""
    try:
        from core.models.config import ModelConfigService

        return ModelConfigService.get_instance().resolve(role_key)
    except Exception as exc:
        logger.warning("ModelConfigService unavailable for role '%s': %s", role_key, exc)
        return None


def _dummy_model(cfg: ModelConfig, **options: Any) -> ChatModelBase:
    """Placeholder for a deployment without a configured model: constructs, errors on invocation.

    ``context_size`` takes part in no computation; it is explicit because resolving the real
    window by model name would inevitably fail.
    """
    return make_chat_model(
        model="dummy-model",
        temperature=cfg.temperature,
        max_tokens=cfg.max_tokens,
        timeout=cfg.timeout,
        base_url="",
        api_key="",
        context_size=4096,
        **options,
    )


def build_model_for_mode(
    resolved, *, mode: Optional[str] = None, stream: bool = True
) -> ChatModelBase:
    """Build one chat model from a resolved provider config for a chat mode.

    The single place that does so: the primary endpoint and every failover candidate are
    built the same way.
    """
    disable_thinking = mode in ("fast", "turbo")
    from core.models.reasoning_effort import resolve_reasoning_effort
    from core.models.thinking_off import control_for_model

    reasoning_effort = resolve_reasoning_effort(resolved.extra, mode)
    model = make_chat_model(
        model=resolved.model_name.replace("openai:", ""),
        temperature=resolved.temperature,
        max_tokens=resolved.max_tokens,
        timeout=resolved.timeout,
        base_url=resolved.base_url,
        api_key=resolved.api_key,
        provider=resolved.provider,
        provider_extra=resolved.provider_extra,
        disable_thinking=disable_thinking,
        reasoning_effort=reasoning_effort,
        context_size=resolved.context_length or None,
        stream=stream,
        api_protocol=(resolved.extra or {}).get("api_protocol"),
        reasoning_effort_is_wire="reasoning_effort_levels" in (resolved.extra or {}),
        reasoning_field=(resolved.extra or {}).get("reasoning_field") or "",
        thinking_off=control_for_model(resolved) if disable_thinking else None,
    )

    model.resolved_model_provider_id = resolved.provider_id
    return model


def get_default_model(
    cfg: ModelConfig | None = None,
    disable_thinking: bool = False,
    reasoning_effort: str | int | None = None,
    stream: bool = False,
) -> ChatModelBase:
    cfg = cfg or ModelConfig()
    resolved = _resolve_or_dummy("main_agent")
    if resolved:
        return build_model_for_mode(
            resolved,
            mode="fast" if disable_thinking else reasoning_effort,
            stream=stream,
        )
    return _dummy_model(
        cfg, disable_thinking=disable_thinking, reasoning_effort=reasoning_effort, stream=stream
    )


def get_summarize_model(
    cfg: ModelConfig | None = None, *, disable_thinking: bool = False
) -> ChatModelBase:
    cfg = cfg or ModelConfig()
    resolved = _resolve_or_dummy("summarizer")
    if resolved:
        from core.models.thinking_off import control_for_model

        # 2.0 OpenAIChatModel takes the bare model name; strip the 1.x "openai:" routing prefix.
        return make_chat_model(
            model=resolved.model_name.replace("openai:", ""),
            temperature=resolved.temperature,
            max_tokens=resolved.max_tokens,
            timeout=resolved.timeout,
            base_url=resolved.base_url,
            api_key=resolved.api_key,
            provider=resolved.provider,
            provider_extra=resolved.provider_extra,
            api_protocol=(resolved.extra or {}).get("api_protocol"),
            reasoning_field=(resolved.extra or {}).get("reasoning_field") or "",
            disable_thinking=disable_thinking,
            thinking_off=control_for_model(resolved) if disable_thinking else None,
        )
    return _dummy_model(cfg, disable_thinking=disable_thinking)


__all__ = [
    "OpenAICompatChatModel",
    "ReasoningEchoChatFormatter",
    "make_chat_model",
    "build_model_for_mode",
    "get_default_model",
    "get_summarize_model",
    "wants_responses",
]


@dataclass
class ChatModelsState:
    HTTP_CLIENTS: dict[tuple[int, float], httpx.AsyncClient] = field(default_factory=dict)


_STATE = ChatModelsState()


def process_state() -> ChatModelsState:
    return _STATE
