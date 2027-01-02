"""Binary file support for DB skills' text-only ``extra_files`` storage.

``AdminSkill.extra_files`` is a JSONB map of ``{relative_path: str}``: it cannot hold
raw bytes (and Postgres rejects NUL), so binary assets are stored as base64 behind a
sentinel prefix and decoded when the skill is materialized. Every writer and reader
uses these helpers.
"""

from __future__ import annotations

import base64
import os
from pathlib import Path
from typing import Dict, Iterable

from core.capabilities.constants import (
    BINARY_EXTENSIONS,
    JUNK_BASENAMES,
    SKILL_EXTRA_FILE_MAX_BYTES,
    SKILL_EXTRA_FILES_MAX_TOTAL_BYTES,
)

# Vanishingly unlikely to appear at the start of a genuine text file.
BINARY_MARKER = "__JX_BINARY_BASE64__:"


def encode_binary(raw: bytes) -> str:
    return BINARY_MARKER + base64.b64encode(raw).decode("ascii")


def is_binary_value(value: object) -> bool:
    return isinstance(value, str) and value.startswith(BINARY_MARKER)


def decode_binary(value: str) -> bytes:
    return base64.b64decode(value[len(BINARY_MARKER):])


def encode_upload(filename: str, raw: bytes) -> str:
    """One file as an extra_files value: marked base64 for a binary extension or non-UTF-8 bytes."""
    _, ext = os.path.splitext(filename)
    if ext.lower() in BINARY_EXTENSIONS:
        return encode_binary(raw)
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return encode_binary(raw)


def pack_directory(root, *, skip_names: Iterable[str] = ()) -> Dict[str, str]:
    """Recursively pack a directory into an ``extra_files`` map.

    Skips ``skip_names``, junk basenames and files over the per-file or total size ceiling.
    """
    root = Path(root)
    skip = set(skip_names) | JUNK_BASENAMES
    extra: Dict[str, str] = {}
    total = 0
    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.name in skip:
            continue
        rel = p.relative_to(root).as_posix()
        if p.stat().st_size > SKILL_EXTRA_FILE_MAX_BYTES:
            continue
        stored = encode_upload(rel, p.read_bytes())
        stored_size = len(stored.encode("utf-8"))
        if total + stored_size > SKILL_EXTRA_FILES_MAX_TOTAL_BYTES:
            continue
        total += stored_size
        extra[rel] = stored
    return extra
