"""Vision provider: send an image + prompt over OpenAI-compat, Anthropic, or Gemini."""

from __future__ import annotations

import asyncio
import base64
import logging
import time
from dataclasses import dataclass
from typing import Any, Optional

import httpx

from core.harness.usage import AttemptUsage, attempt_status_for_exception
from core.models.config import ResolvedModelConfig
from core.models.providers.registry import get_spec
from core.models.usage import record_external_model_attempt
from core.models.vision.prompt import JSON_TEMPLATE_INSTRUCTION
from core.models.vision.schema import VISION_JSON_SCHEMA

logger = logging.getLogger(__name__)

MODE_JSON_SCHEMA = "json_schema"
MODE_JSON_OBJECT = "json_object"
MODE_PLAIN = "plain"
_MODES = (MODE_JSON_SCHEMA, MODE_JSON_OBJECT, MODE_PLAIN)


def _usage_from_payload(raw: Any) -> AttemptUsage:
    u = raw if isinstance(raw, dict) else {}
    details = u.get("prompt_tokens_details") if isinstance(u.get("prompt_tokens_details"), dict) else {}
    return AttemptUsage(
        prompt_tokens=int(u.get("prompt_tokens") or u.get("input_tokens") or u.get("promptTokenCount") or 0),
        completion_tokens=int(u.get("completion_tokens") or u.get("output_tokens") or u.get("candidatesTokenCount") or 0),
        cache_read_tokens=int(
            u.get("cache_read_tokens") or u.get("cache_read_input_tokens")
            or u.get("cachedContentTokenCount") or details.get("cached_tokens") or 0
        ),
        cache_write_tokens=int(u.get("cache_write_tokens") or u.get("cache_creation_input_tokens") or 0),
    )


@dataclass
class VisionCallResult:
    text: str = ""
    mode: str = ""
    error: str = ""
    usage: dict[str, Any] | None = None

    @property
    def ok(self) -> bool:
        return bool(self.text.strip())


def _b64(image_bytes: bytes) -> str:
    return base64.b64encode(image_bytes).decode("ascii")


def _data_uri(image_bytes: bytes, mime_type: str) -> str:
    return f"data:{mime_type};base64,{_b64(image_bytes)}"


def _normalize_base_url(cfg: ResolvedModelConfig) -> str:
    url = (cfg.base_url or "").strip().rstrip("/")
    spec = get_spec(cfg.provider)
    if cfg.provider == "ollama" and url and not url.endswith("/v1"):
        url = f"{url}/v1"
    if not url and spec.base_url_template and "<" not in spec.base_url_template:
        url = spec.base_url_template.rstrip("/")
    return url


class VisionProvider:
    """Invoke a configured multimodal model with tiered structured-output fallback."""

    def __init__(self, cfg: ResolvedModelConfig) -> None:
        self.cfg = cfg
        self.spec = get_spec(cfg.provider)
        self.base_url = _normalize_base_url(cfg)

    async def _record(self, status: str, started: float, mode: str, usage: AttemptUsage | None = None) -> None:
        await record_external_model_attempt(
            self,
            operation_name=self.cfg.model_name,
            provider=self.cfg.provider,
            status=status,
            started=started,
            usage=usage,
            metadata={"source": "vision", "mode": mode},
        )

    async def describe(
        self,
        image_bytes: bytes,
        mime_type: str,
        prompt: str,
        *,
        timeout: Optional[float] = None,
        modes: tuple[str, ...] = _MODES,
    ) -> VisionCallResult:
        errors: list[str] = []
        effective_modes = modes
        if self.cfg.provider == "anthropic":
            effective_modes = (MODE_JSON_SCHEMA,) if MODE_JSON_SCHEMA in modes else ()
        elif self.cfg.provider == "gemini":
            effective_modes = tuple(m for m in modes if m != MODE_JSON_OBJECT)
        for mode in effective_modes:
            started = time.monotonic()
            try:
                result = await self._call(image_bytes, mime_type, prompt, mode, timeout)
            except asyncio.CancelledError:
                await self._record("cancelled", started, mode)
                raise
            except Exception as exc:  # noqa: BLE001
                await self._record(attempt_status_for_exception(exc), started, mode)
                errors.append(f"{mode}: {exc}")
                logger.info("[vision] mode=%s failed: %s", mode, exc)
                continue
            await self._record("success" if result.ok else "failed", started, mode, _usage_from_payload(result.usage))
            if result.ok:
                return result
            errors.append(f"{mode}: empty response")
        return VisionCallResult(error="; ".join(errors) or "no attempt made")

    async def _call(
        self, image_bytes: bytes, mime_type: str, prompt: str, mode: str, timeout: Optional[float],
    ) -> VisionCallResult:
        eff_timeout = timeout or float(self.cfg.timeout or 120)
        if self.cfg.provider == "anthropic":
            return await self._call_anthropic(image_bytes, mime_type, prompt, mode, eff_timeout)
        if self.cfg.provider == "gemini":
            return await self._call_gemini(image_bytes, mime_type, prompt, mode, eff_timeout)
        return await self._call_openai_compat(image_bytes, mime_type, prompt, mode, eff_timeout)

    async def _call_openai_compat(
        self, image_bytes: bytes, mime_type: str, prompt: str, mode: str, timeout: float,
    ) -> VisionCallResult:
        if not self.base_url:
            raise RuntimeError("视觉模型未配置 base_url")
        text_prompt = prompt if mode != MODE_PLAIN else f"{prompt}\n\n{JSON_TEMPLATE_INSTRUCTION}"
        payload: dict[str, Any] = {
            "model": self.cfg.model_name,
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": text_prompt},
                {"type": "image_url", "image_url": {"url": _data_uri(image_bytes, mime_type)}},
            ]}],
            "temperature": 0,
            "max_tokens": self.cfg.max_tokens or 4096,
            "stream": False,
        }
        if mode == MODE_JSON_SCHEMA:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "vision_evidence", "strict": True, "schema": VISION_JSON_SCHEMA},
            }
        elif mode == MODE_JSON_OBJECT:
            payload["response_format"] = {"type": "json_object"}

        headers = {"Content-Type": "application/json"}
        if self.cfg.api_key:
            headers["Authorization"] = f"Bearer {self.cfg.api_key}"
        url = f"{self.base_url}/chat/completions"
        if self.cfg.provider == "azure_openai":
            extra = self.cfg.provider_extra or {}
            deployment = extra.get("deployment") or self.cfg.model_name
            api_version = extra.get("api_version", "")
            url = f"{self.base_url}/openai/deployments/{deployment}/chat/completions"
            if api_version:
                url = f"{url}?api-version={api_version}"
            headers.pop("Authorization", None)
            if self.cfg.api_key:
                headers["api-key"] = self.cfg.api_key

        data = await self._post_json(url, headers, payload, timeout)
        content = ""
        if choices := data.get("choices") or []:
            raw = (choices[0].get("message") or {}).get("content")
            content = "".join(b.get("text", "") for b in raw if isinstance(b, dict)) if isinstance(raw, list) else (raw or "")
        return VisionCallResult(text=content, mode=mode, usage=data.get("usage"))

    async def _call_anthropic(
        self, image_bytes: bytes, mime_type: str, prompt: str, mode: str, timeout: float,
    ) -> VisionCallResult:
        if mode != _MODES[0]:
            raise RuntimeError("anthropic: already attempted")
        base = self.base_url or "https://api.anthropic.com"
        headers = {"Content-Type": "application/json", "anthropic-version": "2023-06-01"}
        if self.cfg.api_key:
            headers["x-api-key"] = self.cfg.api_key
        payload = {
            "model": self.cfg.model_name,
            "max_tokens": self.cfg.max_tokens or 4096,
            "temperature": 0,
            "messages": [{"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": mime_type, "data": _b64(image_bytes)}},
                {"type": "text", "text": f"{prompt}\n\n{JSON_TEMPLATE_INSTRUCTION}"},
            ]}],
        }
        data = await self._post_json(f"{base}/v1/messages", headers, payload, timeout)
        text = "".join(b.get("text", "") for b in (data.get("content") or []) if isinstance(b, dict) and b.get("type") == "text")
        return VisionCallResult(text=text, mode=MODE_PLAIN, usage=data.get("usage"))

    async def _call_gemini(
        self, image_bytes: bytes, mime_type: str, prompt: str, mode: str, timeout: float,
    ) -> VisionCallResult:
        if mode == MODE_JSON_OBJECT:
            raise RuntimeError("gemini: mode not applicable")
        base = self.base_url or "https://generativelanguage.googleapis.com/v1beta"
        url = f"{base}/models/{self.cfg.model_name}:generateContent"
        headers = {"Content-Type": "application/json"}
        if self.cfg.api_key:
            headers["x-goog-api-key"] = self.cfg.api_key
        text_prompt = prompt if mode != MODE_PLAIN else f"{prompt}\n\n{JSON_TEMPLATE_INSTRUCTION}"
        gen_cfg: dict[str, Any] = {"temperature": 0}
        if mode == MODE_JSON_SCHEMA:
            gen_cfg["responseMimeType"] = "application/json"
        payload = {
            "contents": [{"role": "user", "parts": [
                {"text": text_prompt},
                {"inline_data": {"mime_type": mime_type, "data": _b64(image_bytes)}},
            ]}],
            "generationConfig": gen_cfg,
        }
        data = await self._post_json(url, headers, payload, timeout)
        text = ""
        if candidates := data.get("candidates") or []:
            parts = (candidates[0].get("content") or {}).get("parts") or []
            text = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
        return VisionCallResult(text=text, mode=mode, usage=data.get("usageMetadata"))

    @staticmethod
    async def _post_json(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(url, headers=headers, json=payload)
        if response.status_code >= 400:
            raise RuntimeError(f"HTTP {response.status_code}: {response.text[:400]}")
        return response.json()
