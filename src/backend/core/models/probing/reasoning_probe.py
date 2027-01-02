"""Configuration-time discovery of reasoning levels; never persists model settings."""

from __future__ import annotations

import re
from typing import Any

import httpx
from core.models.constants import EFFORT_KEYS, PROTOCOL_CHAT, PROTOCOL_RESPONSES
from core.models.http_clients import bearer_headers
from core.models.probing.protocol_probe import detect_api_protocol
from core.models.providers.registry import ProviderSpec, get_spec

_SSE_ERROR_RE = re.compile(
    r'(?:"(?:type|event)"\s*:\s*"(?:error|response.failed)"|event:\s*(?:error|response.failed)|"error"\s*:\s*\{)'
)


def _result(
    keys: list[str], source: str, notes: list[str], numeric_range=None, complete=True
) -> dict:
    keys = [key for key in EFFORT_KEYS if key in keys]
    default = (
        "medium" if "medium" in keys else ("high" if "high" in keys else next(iter(keys), None))
    )
    return {
        "levels": [{"key": key, "value": key} for key in keys],
        "default": default,
        "source": source,
        "notes": notes,
        "numeric_range": numeric_range,
        "complete": complete,
    }


def _declared_error(message: str) -> tuple[list[str], list[int] | None]:
    if not re.search(r"reasoning[ _-]?effort", message, re.I):
        return [], None
    match = re.search(r"(?:should|must|supported|allowed|valid values|accepts).+", message, re.I)
    if not match:
        return [], None
    declaration = match.group()
    keys = [key for key in re.findall(r"[\'\"]([a-z]+)[\'\"]", declaration) if key in EFFORT_KEYS]
    bounds = re.search(r"(?:within|range)\s*\[\s*(\d+)\s*,\s*(\d+)\s*\]", declaration, re.I)
    return keys, ([int(bounds[1]), int(bounds[2])] if bounds else None)


async def _declared_in_models(
    client: httpx.AsyncClient, base_url: str, headers: dict[str, str], model_name: str
) -> dict[str, Any] | None:
    """The answer the ``/models`` listing settles, or None when it says nothing about levels."""
    metadata = await client.get(f"{base_url}/models", headers=headers)
    if metadata.status_code in (401, 403):
        return _result(
            [], "unknown", [f"Metadata: HTTP {metadata.status_code}; check credentials."]
        )
    if metadata.status_code != 200:
        return None
    body = metadata.json()
    for row in body.get("data", []) if isinstance(body, dict) else []:
        if not isinstance(row, dict) or row.get("id") != model_name:
            continue
        for field in ("supported_reasoning_efforts", "reasoning_efforts"):
            if isinstance(values := row.get(field), list):
                keys = [v for v in values if isinstance(v, str) and v in EFFORT_KEYS]
                if keys:
                    return _result(keys, "model_metadata", [f"Declared by /models: {field}."])
    return None


def _effort_request(
    spec: ProviderSpec, api_protocol: str, model_name: str, key: str
) -> tuple[str, dict[str, Any]]:
    """``(path, body)`` of the smallest streamed request that names the effort ``key``."""
    if api_protocol == PROTOCOL_RESPONSES:
        return "/responses", {
            "model": model_name,
            "input": "Hi",
            "reasoning": {"effort": key},
            "max_output_tokens": 32,
            "stream": True,
            "store": False,
        }
    payload: dict[str, Any] = {
        "model": model_name,
        "messages": [{"role": "user", "content": "Hi"}],
        "max_tokens": 32,
        "stream": True,
        "chat_template_kwargs": {"thinking": True, "reasoning_effort": key},
    }
    if spec.reasoning_effort_top_level:
        payload["reasoning_effort"] = key
    return "/chat/completions", payload


async def _try_each_effort(send, notes: list[str]) -> dict[str, Any]:
    """Send one request per level; stop early when the endpoint declares its levels or fails."""
    accepted: list[str] = []
    complete = True
    for key in ("medium", "low", "high", "xhigh", "max"):
        try:
            response = await send(key)
        except httpx.HTTPError as exc:
            notes.append(f"{key}: {type(exc).__name__}; result unknown.")
            complete = False
            break
        status = response.status_code
        if status in (401, 403, 429) or status >= 500:
            notes.append(f"{key}: HTTP {status}; remaining probes skipped.")
            complete = False
            break
        if status == 200 and not _SSE_ERROR_RE.search(response.text):
            accepted.append(key)
            notes.append(f"{key}: accepted (actual reasoning effect is not verified).")
            continue
        complete = False
        if status == 200:
            notes.append(f"{key}: stream reported an error; result unknown.")
        elif status in (400, 422):
            declared, bounds = _declared_error(response.text)
            if declared or bounds:
                return _result(
                    declared,
                    "validation_error",
                    notes + ["Accepted values declared in parameter validation."],
                    bounds,
                )
            notes.append(f"{key}: rejected; no supported-value declaration.")
        else:
            notes.append(f"{key}: HTTP {status}; result unknown.")
    return _result(accepted, "accepted_probe" if accepted else "unknown", notes, complete=complete)


async def discover_reasoning_efforts(
    *,
    provider: str,
    base_url: str,
    api_key: str,
    model_name: str,
    api_protocol: str | None = None,
    timeout: int = 12,
) -> dict[str, Any]:
    spec = get_spec(provider)
    notes: list[str] = []
    if spec.engine != "openai":
        return _result(
            [], "unknown", ["This vendor needs manual configuration of thinking settings."]
        )
    headers = bearer_headers(api_key)
    base_url = base_url.strip().rstrip("/")
    if not base_url or not model_name:
        return _result([], "unknown", ["Model name and endpoint are required."])

    async with httpx.AsyncClient(timeout=timeout) as client:
        try:
            if declared := await _declared_in_models(client, base_url, headers, model_name):
                return declared
        except (httpx.HTTPError, ValueError):
            notes.append("Metadata unavailable; trying small parameter probes.")

        if api_protocol not in (PROTOCOL_RESPONSES, PROTOCOL_CHAT):
            api_protocol = PROTOCOL_CHAT
            if spec.speaks_responses:
                detected = await detect_api_protocol(
                    base_url=base_url, api_key=api_key, model_name=model_name, timeout=timeout
                )
                api_protocol = detected.protocol
                if not api_protocol:
                    return _result(
                        [],
                        "unknown",
                        notes + ["Protocol unknown; select a protocol and retry."],
                    )

        async def send(key: str) -> httpx.Response:
            path, payload = _effort_request(spec, api_protocol, model_name, key)
            return await client.post(f"{base_url}{path}", headers=headers, json=payload)

        return await _try_each_effort(send, notes)
