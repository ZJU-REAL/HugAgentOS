from __future__ import annotations
import json
from features.knowledge.constants import CONTENT_FIELD_MAX_BYTES

def milvus_literal(value: str) -> str:
    """Quote a value as a Milvus string literal (escapes quotes and backslashes)."""
    return json.dumps(value)

def truncate_utf8(text: str, max_bytes: int = CONTENT_FIELD_MAX_BYTES) -> str:
    """Truncate by UTF-8 bytes (Milvus VARCHAR limits count bytes), never inside a character."""
    if not text:
        return ""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", "ignore")
