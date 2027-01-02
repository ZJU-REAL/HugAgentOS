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
from agentscope.message import Msg, TextBlock
from core.models.audio_transcription import test_audio_connection
from core.models.chat.factory import make_chat_model
from core.models.chat.options import ChatModelOptions
from core.models.constants import PROBE_VERSION
from core.models.probing.context_probe import discover_context_length
from core.models.probing.protocol_probe import ProtocolProbeResult, detect_api_protocol
from core.models.probing.reasoning_field import autofill_reasoning_field
from core.models.probing.target import ProbeTarget
from core.models.probing.thinking_off import autofill_thinking_off
from core.models.providers.registry import get_spec, split_provider_extra

logger = logging.getLogger(__name__)


async def autofill_context_length(target: ProbeTarget) -> None:
    """Fill an empty ``context_length`` in place by asking the upstream, on save."""
    if target.provider_type != "chat":
        return
    target.extra.pop("context_length_source", None)
    if target.extra.get("context_length"):
        return
    result = await discover_context_length(
        provider=target.provider,
        base_url=target.base_url,
        api_key=target.api_key,
        model_name=target.model_name,
        allow_error_probe=False,
    )
    if not result.found:
        logger.info(
            "[models] context_length auto-detect found nothing for %s: %s",
            target.model_name,
            "; ".join(result.notes),
        )
        return
    target.extra["context_length"] = result.context_length
    target.extra["context_length_source"] = result.source
    logger.info(
        "[models] context_length auto-detected for %s: %d (%s)",
        target.model_name,
        result.context_length,
        result.detail,
    )


def record_api_protocol(extra: dict, result: ProtocolProbeResult) -> None:
    """Write a conclusive protocol probe into ``extra``, marked as probed by this version."""
    extra["api_protocol"] = result.protocol
    extra["api_protocol_source"] = "probe"
    extra["api_protocol_probe_version"] = PROBE_VERSION


async def autofill_api_protocol(target: ProbeTarget) -> None:
    """Record which OpenAI wire protocol this endpoint speaks, on save."""
    if target.provider_type != "chat" or not get_spec(target.provider).speaks_responses:
        return
    target.extra.pop("api_protocol_source", None)
    if target.extra.get("api_protocol"):
        return
    result = await detect_api_protocol(
        base_url=target.base_url, api_key=target.api_key, model_name=target.model_name
    )
    if not result.found:
        logger.info(
            "[models] api_protocol probe inconclusive for %s: %s",
            target.model_name,
            "; ".join(result.notes),
        )
        return
    record_api_protocol(target.extra, result)
    logger.info(
        "[models] api_protocol auto-detected for %s: %s (HTTP %s)",
        target.model_name,
        result.protocol,
        result.status_code,
    )


async def autofill_endpoint_facts(target: ProbeTarget) -> None:
    """Probe what saving records about an endpoint: context window, wire protocol, thinking
    field and how to turn thinking off.

    The context window is independent and runs alongside. The thinking field (probed only
    for endpoints driven over ``/chat/completions``) and the thinking-off control (probed on
    the endpoint's own wire) both depend on the protocol, so they wait for it.
    """

    async def _protocol_then_thinking() -> None:
        await autofill_api_protocol(target)
        if target.provider_type == "chat":
            await asyncio.gather(autofill_reasoning_field(target), autofill_thinking_off(target))

    await asyncio.gather(autofill_context_length(target), _protocol_then_thinking())


def _outcome(started: float, error: Optional[str]) -> dict:
    latency = int((time.monotonic() - started) * 1000)
    return {"success": error is None, "latency_ms": latency, "error": error}


async def _http_ping(url: str, headers: dict, payload: dict, timeout: int = 15) -> dict:
    start = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(url, headers=headers, json=payload)
    except Exception as exc:
        return _outcome(start, str(exc))
    if resp.status_code == 200:
        return _outcome(start, None)
    return _outcome(start, f"HTTP {resp.status_code}: {resp.text[:200]}")


def _ping_body(target: ProbeTarget) -> Optional[tuple[str, dict]]:
    """``(path, smallest request)`` for the target's purpose on an OpenAI-style endpoint."""
    model = target.model_name
    if target.provider_type == "chat":
        messages = [{"role": "user", "content": "hi"}]
        body = {"model": model, "messages": messages, "max_tokens": 5, "stream": True}
        return "/chat/completions", body
    if target.provider_type == "embedding":
        return "/embeddings", {"model": model, "input": "test"}
    if target.provider_type == "reranker":
        return "/rerank", {"model": model, "query": "test", "documents": ["a", "b"]}
    return None


async def _ping_openai_compat(target: ProbeTarget) -> dict:
    ping = _ping_body(target)
    if ping is None:
        error = f"Unknown type: {target.provider_type}"
        return {"success": False, "latency_ms": 0, "error": error}
    path, payload = ping
    # The key is sent even when empty: a blank key on a public endpoint is reported here,
    # as the form's test always has.
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {target.api_key}"}
    return await _http_ping(f"{target.base_url.rstrip('/')}{path}", headers, payload)


async def _ping_azure(target: ProbeTarget) -> dict:
    deployment = target.extra.get("deployment", "")
    api_version = target.extra.get("api_version", "")
    if not deployment or not api_version:
        return {"success": False, "latency_ms": 0, "error": "Azure 需要 deployment 与 api_version"}
    base = target.base_url.rstrip("/")
    url = f"{base}/openai/deployments/{deployment}/chat/completions?api-version={api_version}"
    return await _http_ping(
        url,
        {"Content-Type": "application/json", "api-key": target.api_key},
        {"messages": [{"role": "user", "content": "hi"}], "max_tokens": 5},
    )


async def _ping_via_model(target: ProbeTarget) -> dict:
    """Native/litellm vendors: build the model and issue one minimal non-streaming call."""
    extra = target.extra
    start = time.monotonic()
    try:
        model = make_chat_model(
            ChatModelOptions(
                model=target.model_name,
                temperature=0.0,
                max_tokens=16,
                base_url=target.base_url,
                api_key=target.api_key,
                provider=target.provider,
                provider_extra=split_provider_extra(get_spec(target.provider), extra),
                context_size=int(extra.get("context_length") or 0) or 4096,
                api_protocol=extra.get("api_protocol"),
            )
        )
        ping_msg = Msg(name="user", content=[TextBlock(type="text", text="hi")], role="user")
        await asyncio.wait_for(model([ping_msg]), timeout=30)
        return _outcome(start, None)
    except Exception as exc:
        return _outcome(start, str(exc)[:300])


async def check_connection(target: ProbeTarget) -> dict:
    if target.provider_type == "audio":
        return await test_audio_connection(target.base_url, target.api_key, target.model_name)
    spec = get_spec(target.provider)
    if spec.engine != "openai":
        return await _ping_via_model(target)
    if spec.id == "azure_openai":
        return await _ping_azure(target)
    return await _ping_openai_compat(target)
