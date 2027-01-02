"""How a native tool answers the model."""

from __future__ import annotations

import asyncio
import base64
import json
from typing import Any, Awaitable, Optional

from agentscope.message import Base64Source, DataBlock, TextBlock
from agentscope.tool._response import ToolChunk


class ToolFailure(Exception):
    """A refusal or failure inside a tool body, as the JSON the model reads."""

    def __init__(self, error: Any, **details: Any) -> None:
        super().__init__(str(error))
        self.payload: dict[str, Any] = {"error": error, **details}


def text_result(text: str, **extra: Any) -> ToolChunk:
    return ToolChunk(content=[TextBlock(type="text", text=text)], **extra)


def resp_json(payload: dict[str, Any]) -> ToolChunk:
    return text_result(json.dumps(payload, ensure_ascii=False))


async def answered(work: Awaitable[dict[str, Any] | ToolChunk]) -> ToolChunk:
    """The result of a tool body: its payload as JSON, or the failure it raised."""
    try:
        result = await work
    except ToolFailure as failure:
        result = failure.payload
    return result if isinstance(result, ToolChunk) else resp_json(result)


async def resp_image(
    image_bytes: bytes, mime_type: str, *, name: str, meta: Optional[dict[str, Any]] = None
) -> ToolChunk:
    """Return image bytes inline as a DataBlock alongside a JSON metadata block."""
    payload = {"type": "image", "mime_type": mime_type, "size": len(image_bytes), **(meta or {})}
    data = await asyncio.to_thread(lambda: base64.b64encode(image_bytes).decode("ascii"))
    source = Base64Source(type="base64", media_type=mime_type, data=data)
    return ToolChunk(
        content=[*resp_json(payload).content, DataBlock(type="data", source=source, name=name)]
    )
