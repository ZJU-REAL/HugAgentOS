"""Vision bridge service: validate images, invoke provider, parse evidence, cache."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Literal, Optional

from core.config.settings import settings
from core.models.config import ModelConfigService, ResolvedModelConfig
from core.models.vision.prompt import build_vision_prompt
from core.models.vision.provider import VisionProvider
from core.models.vision.schema import VisionEvidence, parse_evidence

logger = logging.getLogger(__name__)

VISION_ROLE_KEY = "vision"
MAX_IMAGE_BYTES = settings.vision.max_image_bytes
CACHE_TTL_SECONDS = settings.vision.cache_ttl_seconds
MAX_CONCURRENCY = settings.vision.max_concurrency
CALL_TIMEOUT_SECONDS = settings.vision.call_timeout_seconds
_CACHE_PREFIX = "vision:ev:v2:"

_MAGIC: tuple[tuple[bytes, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"BM", "image/bmp"),
)


def sniff_mime(image_bytes: bytes, declared: str = "") -> Optional[str]:
    """Identify true image MIME type from magic bytes; returns None if unrecognized."""
    for magic, mime in _MAGIC:
        if image_bytes.startswith(magic):
            return mime
    if image_bytes[:4] == b"RIFF" and image_bytes[8:12] == b"WEBP":
        return "image/webp"
    return None


@dataclass
class VisionResult:
    evidence: VisionEvidence
    model: str = ""
    provider: str = ""
    mode: str = ""
    cached: bool = False
    duration_seconds: float = 0.0
    attempts: list[dict[str, Any]] = field(default_factory=list)

    def to_meta(self) -> dict[str, Any]:
        return {
            "model": self.model, "provider": self.provider, "mode": self.mode,
            "cached": self.cached, "duration_seconds": round(self.duration_seconds, 2), "attempts": self.attempts,
        }


def model_supports_vision(cfg: Optional[ResolvedModelConfig]) -> bool:
    """Whether *cfg* declares native multimodal capability."""
    return bool(cfg is not None and (cfg.extra or {}).get("supports_vision"))


def effective_model_supports_vision(provider_id: str = "") -> bool:
    """Whether the active model for this turn reads images natively."""
    try:
        service = ModelConfigService.get_instance()
        pid = (provider_id or "").strip()
        cfg = service.resolve_provider(pid) if pid else None
        return model_supports_vision(cfg or service.resolve("main_agent"))
    except Exception as exc:  # noqa: BLE001
        logger.warning("[vision] capability probe failed, assuming text-only: %s", exc)
        return False


VisionMode = Literal["native", "bridge", "none"]


def resolve_vision_mode(provider_id: str = "") -> VisionMode:
    """Resolve turn image handling: native, bridge, or none."""
    if effective_model_supports_vision(provider_id):
        return "native"
    try:
        return "bridge" if is_available() else "none"
    except Exception as exc:  # noqa: BLE001
        logger.warning("[vision] bridge availability probe failed: %s", exc)
        return "none"


def resolve_vision_config() -> Optional[ResolvedModelConfig]:
    """Resolve the vision role config, falling back to a multimodal main_agent."""
    service = ModelConfigService.get_instance()
    if (cfg := service.resolve(VISION_ROLE_KEY)) is not None:
        return cfg
    main = service.resolve("main_agent")
    return main if model_supports_vision(main) else None


def is_available() -> bool:
    return resolve_vision_config() is not None


class VisionBridge:
    """Process-wide singleton turning images into structured text evidence."""

    _instance: Optional["VisionBridge"] = None

    def __init__(self) -> None:
        self._semaphore = asyncio.Semaphore(MAX_CONCURRENCY)

    @classmethod
    def get_instance(cls) -> "VisionBridge":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    async def describe(
        self, image_bytes: bytes, mime_type: str = "", *, focus: Optional[str] = None, use_cache: bool = True,
    ) -> Optional[VisionResult]:
        if not image_bytes:
            return None
        if len(image_bytes) > MAX_IMAGE_BYTES:
            logger.warning("[vision] image rejected: %d bytes exceeds limit %d", len(image_bytes), MAX_IMAGE_BYTES)
            return None
        if (real_mime := sniff_mime(image_bytes, mime_type)) is None:
            logger.warning("[vision] image rejected: unrecognized format (declared=%s)", mime_type)
            return None
        if (cfg := resolve_vision_config()) is None:
            return None

        cache_key = self._cache_key(hashlib.sha256(image_bytes).hexdigest(), focus, cfg)
        if use_cache and (cached := await self._cache_get(cache_key)) is not None:
            return cached

        async with self._semaphore:
            result = await self._describe_uncached(image_bytes, real_mime, focus, cfg)
        if result is not None and use_cache:
            await self._cache_set(cache_key, result)
        return result

    async def describe_many(
        self, images: list[tuple[bytes, str]], *, focus: Optional[str] = None,
    ) -> list[Optional[VisionResult]]:
        if not images:
            return []
        return list(await asyncio.gather(*(self.describe(data, mime, focus=focus) for data, mime in images)))

    async def _describe_uncached(
        self, image_bytes: bytes, mime_type: str, focus: Optional[str], cfg: ResolvedModelConfig,
    ) -> Optional[VisionResult]:
        started = time.monotonic()
        provider = VisionProvider(cfg)
        prompt = build_vision_prompt(image_kind="inline", focus=focus)
        call = await provider.describe(image_bytes, mime_type, prompt, timeout=CALL_TIMEOUT_SECONDS)
        attempts = [{"mode": call.mode or "n/a", "ok": call.ok, "error": call.error or None}]
        if not call.ok:
            logger.warning("[vision] all modes failed: %s", call.error)
            return None

        evidence = parse_evidence(call.text)
        if evidence is None or evidence.is_empty():
            logger.info("[vision] unusable structure from mode=%s, retrying as plain", call.mode)
            retry = await provider.describe(
                image_bytes, mime_type, prompt, timeout=CALL_TIMEOUT_SECONDS, modes=("plain",),
            )
            attempts.append({"mode": "plain-retry", "ok": retry.ok, "error": retry.error or None})
            evidence = parse_evidence(retry.text) if retry.ok else None
            if evidence is None or evidence.is_empty():
                logger.warning("[vision] retry still unusable; giving up")
                return None
            call = retry

        return VisionResult(
            evidence=evidence, model=cfg.model_name, provider=cfg.provider,
            mode=call.mode, duration_seconds=time.monotonic() - started, attempts=attempts,
        )

    @staticmethod
    def _cache_key(digest: str, focus: Optional[str], cfg: ResolvedModelConfig) -> str:
        focus_digest = hashlib.sha256((focus or "").encode("utf-8")).hexdigest()[:12]
        model_digest = hashlib.sha256(f"{cfg.provider}|{cfg.model_name}".encode("utf-8")).hexdigest()[:12]
        return f"{_CACHE_PREFIX}{digest}:{model_digest}:{focus_digest}"

    @staticmethod
    async def _cache_get(key: str) -> Optional[VisionResult]:
        try:
            from core.infra.ephemeral import get_ephemeral_state

            if not (raw := await get_ephemeral_state().get(key)):
                return None
            payload = json.loads(raw)
            return VisionResult(
                evidence=VisionEvidence.model_validate(payload["evidence"]),
                model=payload.get("model", ""),
                provider=payload.get("provider", ""),
                mode=payload.get("mode", ""),
                cached=True,
                duration_seconds=payload.get("duration_seconds", 0.0),
                attempts=payload.get("attempts") or [],
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("[vision] cache read skipped: %s", exc)
            return None

    @staticmethod
    async def _cache_set(key: str, result: VisionResult) -> None:
        try:
            from core.infra.ephemeral import get_ephemeral_state

            payload = json.dumps(
                {
                    "evidence": result.evidence.model_dump(exclude_none=True),
                    "model": result.model, "provider": result.provider, "mode": result.mode,
                    "duration_seconds": result.duration_seconds, "attempts": result.attempts,
                },
                ensure_ascii=False,
            )
            await get_ephemeral_state().put(key, payload, ttl=CACHE_TTL_SECONDS)
        except Exception as exc:  # noqa: BLE001
            logger.debug("[vision] cache write skipped: %s", exc)


def get_vision_bridge() -> VisionBridge:
    return VisionBridge.get_instance()
