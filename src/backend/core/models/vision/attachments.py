"""Transcribe uploaded image attachments into injectable text via VisionBridge."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Optional

logger = logging.getLogger(__name__)


@dataclass
class AttachmentVisionResult:
    text: str = ""
    names: list[str] = field(default_factory=list)
    model: str = ""
    ok: bool = False
    duration_seconds: float = 0.0

    @property
    def count(self) -> int:
        return len(self.names)


def image_attachments(
    uploaded_files: list[dict[str, Any]], *, is_image: Callable[[dict[str, Any]], bool],
) -> list[dict[str, Any]]:
    return [f for f in (uploaded_files or []) if is_image(f)]


async def transcribe_attachments(
    image_files: list[dict[str, Any]], *, user_id: Optional[str] = None, download_bytes: Callable[..., Optional[bytes]],
) -> Optional[AttachmentVisionResult]:
    """Transcribe image attachments into text, or return a fallback reminder."""
    if not image_files:
        return None
    from core.models.vision import get_vision_bridge, render_many, render_unavailable
    from core.models.vision.service import is_available

    names = [f.get("name") or "图片" for f in image_files]
    if not is_available():
        return AttachmentVisionResult(text=render_unavailable(names), names=names)

    payloads: list[tuple[bytes, str]] = []
    kept_names: list[str] = []
    # Database and object-storage reads: off the event loop, all images at once.
    contents = await asyncio.gather(*(
        asyncio.to_thread(download_bytes, f.get("file_id") or "", f.get("name") or "image", "Vision bridge", user_id=user_id)
        for f in image_files
    ))
    for f, raw in zip(image_files, contents):
        if raw:
            payloads.append((raw, (f.get("mime_type") or "").lower()))
            kept_names.append(f.get("name") or "图片")
    if not payloads:
        return None

    started = time.monotonic()
    results = await get_vision_bridge().describe_many(payloads)
    elapsed = time.monotonic() - started
    pairs = [(name, r.evidence) for name, r in zip(kept_names, results) if r is not None]
    if not pairs:
        logger.warning("[vision] all %d attachment reads failed", len(payloads))
        return AttachmentVisionResult(
            text=render_unavailable(kept_names, reason="视觉模型调用失败"),
            names=kept_names, duration_seconds=elapsed,
        )
    model_name = next((r.model for r in results if r is not None), "")
    return AttachmentVisionResult(
        text=render_many(pairs, model=model_name), names=kept_names,
        model=model_name, ok=True, duration_seconds=elapsed,
    )
