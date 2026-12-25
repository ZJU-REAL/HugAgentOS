"""What saving or testing a model provider asks its endpoint.

``check_connection`` sends one minimal request the way the runtime would. The ``autofill_*``
functions record facts about the endpoint (context window, wire protocol, thinking field) in
``extra_config`` at save time, so the runtime reads them instead of guessing.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Optional

import httpx

logger = logging.getLogger(__name__)


async def autofill_context_length(
    provider: str,
    provider_type: str,
    base_url: str,
    api_key: str,
    model_name: str,
    extra_config: Optional[dict],
) -> None:
    """Fill an empty ``context_length`` in place by asking the upstream, on save."""
    if not isinstance(extra_config, dict) or provider_type != "chat":
        return
    extra_config.pop("context_length_source", None)
    if extra_config.get("context_length"):
        return
    from core.models.providers.context_probe import discover_context_length

    result = await discover_context_length(
        provider=provider,
        base_url=base_url,
        api_key=api_key,
        model_name=model_name,
        allow_error_probe=False,
    )
    if not result.found:
        logger.info(
            "[models] context_length auto-detect found nothing for %s: %s",
            model_name,
            "; ".join(result.notes),
        )
        return
    extra_config["context_length"] = result.context_length
    extra_config["context_length_source"] = result.source
    logger.info(
        "[models] context_length auto-detected for %s: %d (%s)",
        model_name,
        result.context_length,
        result.detail,
    )


async def autofill_api_protocol(
    provider: str,
    provider_type: str,
    base_url: str,
    api_key: str,
    model_name: str,
    extra_config: Optional[dict],
) -> None:
    """Record which OpenAI wire protocol this endpoint speaks, on save."""
    if not isinstance(extra_config, dict) or provider_type != "chat":
        return
    from core.models.providers.registry import get_spec

    if not get_spec(provider).speaks_responses:
        return
    extra_config.pop("api_protocol_source", None)
    if extra_config.get("api_protocol"):
        return
    from core.models.constants import PROBE_VERSION
    from core.models.providers.protocol_probe import detect_api_protocol

    result = await detect_api_protocol(base_url=base_url, api_key=api_key, model_name=model_name)
    if not result.found:
        logger.info(
            "[models] api_protocol probe inconclusive for %s: %s",
            model_name,
            "; ".join(result.notes),
        )
        return
    extra_config["api_protocol"] = result.protocol
    extra_config["api_protocol_source"] = "probe"
    extra_config["api_protocol_probe_version"] = PROBE_VERSION
    logger.info(
        "[models] api_protocol auto-detected for %s: %s (HTTP %s)",
        model_name,
        result.protocol,
        result.status_code,
    )


async def autofill_endpoint_facts(
    provider: str,
    provider_type: str,
    base_url: str,
    api_key: str,
    model_name: str,
    extra_config: Optional[dict],
) -> None:
    """Probe what saving records about an endpoint: context window, wire protocol, thinking
    field and how to turn thinking off.

    The context window is independent and runs alongside. The thinking field (probed only
    for endpoints driven over ``/chat/completions``) and the thinking-off control (probed on
    the endpoint's own wire) both depend on the protocol, so they wait for it.
    """

    async def _protocol_then_reasoning_field() -> None:
        await autofill_api_protocol(
            provider, provider_type, base_url, api_key, model_name, extra_config
        )
        if isinstance(extra_config, dict) and provider_type == "chat":
            from core.models.reasoning_fields import autofill_reasoning_field
            from core.models.thinking_off import autofill_thinking_off

            facts = dict(
                provider=provider,
                base_url=base_url,
                api_key=api_key,
                model_name=model_name,
                extra=extra_config,
            )
            await asyncio.gather(autofill_reasoning_field(**facts), autofill_thinking_off(**facts))

    await asyncio.gather(
        autofill_context_length(
            provider, provider_type, base_url, api_key, model_name, extra_config
        ),
        _protocol_then_reasoning_field(),
    )


async def _http_ping(url: str, headers: dict, payload: dict, timeout: int = 15) -> dict:
    start = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(url, headers=headers, json=payload)
        latency = int((time.monotonic() - start) * 1000)
        if resp.status_code == 200:
            return {"success": True, "latency_ms": latency, "error": None}
        return {
            "success": False,
            "latency_ms": latency,
            "error": f"HTTP {resp.status_code}: {resp.text[:200]}",
        }
    except Exception as exc:
        return {
            "success": False,
            "latency_ms": int((time.monotonic() - start) * 1000),
            "error": str(exc),
        }


async def _ping_openai_compat(
    provider_type: str, base_url: str, api_key: str, model_name: str
) -> dict:
    base_url = base_url.rstrip("/")
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"}
    probes = {
        "chat": (
            "/chat/completions",
            {
                "model": model_name,
                "messages": [{"role": "user", "content": "hi"}],
                "max_tokens": 5,
                "stream": True,
            },
        ),
        "embedding": ("/embeddings", {"model": model_name, "input": "test"}),
        "reranker": ("/rerank", {"model": model_name, "query": "test", "documents": ["a", "b"]}),
    }
    if provider_type not in probes:
        return {"success": False, "latency_ms": 0, "error": f"Unknown type: {provider_type}"}
    path, payload = probes[provider_type]
    return await _http_ping(f"{base_url}{path}", headers, payload)


async def _ping_azure(base_url: str, api_key: str, extra: dict) -> dict:
    deployment, api_version = (extra or {}).get("deployment", ""), (extra or {}).get(
        "api_version", ""
    )
    if not deployment or not api_version:
        return {"success": False, "latency_ms": 0, "error": "Azure 需要 deployment 与 api_version"}
    url = f"{base_url.rstrip('/')}/openai/deployments/{deployment}/chat/completions?api-version={api_version}"
    return await _http_ping(
        url,
        {"Content-Type": "application/json", "api-key": api_key},
        {"messages": [{"role": "user", "content": "hi"}], "max_tokens": 5},
    )


async def _ping_via_model(
    provider: str, base_url: str, api_key: str, model_name: str, extra: dict
) -> dict:
    """Native/litellm vendors: build the model and issue one minimal non-streaming call."""
    from agentscope.message import Msg, TextBlock
    from core.models.chat_models import make_chat_model
    from core.models.providers.registry import get_spec, split_provider_extra

    spec = get_spec(provider)
    start = time.monotonic()
    try:
        model = make_chat_model(
            model=model_name,
            temperature=0.0,
            max_tokens=16,
            timeout=30,
            base_url=base_url,
            api_key=api_key,
            provider=provider,
            provider_extra=split_provider_extra(spec, extra or {}),
            stream=False,
            context_size=int((extra or {}).get("context_length") or 0) or 4096,
            api_protocol=(extra or {}).get("api_protocol"),
        )
        ping_msg = Msg(name="user", content=[TextBlock(type="text", text="hi")], role="user")
        await asyncio.wait_for(model([ping_msg]), timeout=30)
        return {
            "success": True,
            "latency_ms": int((time.monotonic() - start) * 1000),
            "error": None,
        }
    except Exception as exc:
        return {
            "success": False,
            "latency_ms": int((time.monotonic() - start) * 1000),
            "error": str(exc)[:300],
        }


async def check_connection(
    provider: str,
    provider_type: str,
    base_url: str,
    api_key: str,
    model_name: str,
    extra_config: Optional[dict] = None,
) -> dict:
    from core.models.providers.registry import get_spec

    spec, extra = get_spec(provider), extra_config or {}
    if provider_type == "audio":
        from core.chat.audio_transcription import test_audio_connection

        return await test_audio_connection(base_url, api_key, model_name)
    if spec.engine == "openai":
        if spec.id == "azure_openai":
            return await _ping_azure(base_url, api_key, extra)
        return await _ping_openai_compat(provider_type, base_url, api_key, model_name)
    return await _ping_via_model(provider, base_url, api_key, model_name, extra)
