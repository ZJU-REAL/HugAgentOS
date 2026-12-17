"""Capability kinds and portable identity segments, independent of host storage."""
import re
from core.capabilities.constants import WINDOWS_RESERVED_NAMES


_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")


def safe_segment(value: str) -> str:
    """A single path segment safe on every platform, or ``ValueError``."""
    seg = (value or "").strip()
    if seg != value or seg.endswith((".", " ")) or not _SEGMENT_RE.match(seg) or seg in (".", ".."):
        raise ValueError(f"unsafe path segment: {value!r}")
    if seg.split(".")[0].upper() in WINDOWS_RESERVED_NAMES:
        raise ValueError(f"reserved name: {value!r}")
    return seg
