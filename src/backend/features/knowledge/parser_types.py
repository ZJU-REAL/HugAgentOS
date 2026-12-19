"""parser types responsibilities."""
from __future__ import annotations
from dataclasses import dataclass, field
from typing import Optional

@dataclass
class ChildChunk:
    child_id: str
    content: str
    index: int          # position within parent

@dataclass
class ParentChunk:
    parent_id: str
    content: str        # full parent text, returned to LLM on retrieval
    children: list[ChildChunk]
    char_start: Optional[int] = None
    char_end: Optional[int] = None

@dataclass
class RawAsset:
    """A non-text medium extracted from the source document, before persistence."""
    data: bytes
    placeholder: str
    kind: str = "image"
    mime_type: str = "application/octet-stream"
    text_content: str = ""          # 图注 / OCR（音视频接入后：ASR 转写）
    locator: dict = field(default_factory=dict)
    index: int = 0
