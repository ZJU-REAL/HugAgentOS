"""Shared JSON parsing, nested-field extraction, and SVG QR rendering helpers."""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)


def loads_json(s: str) -> Any:
    try:
        return json.loads((s or "").strip() or "null")
    except (ValueError, TypeError):
        return None


def make_qr_data_uri(url: Optional[str], *, log_tag: str = "cli") -> Optional[str]:
    """Render a verification URL as an SVG QR-code data-URI (returns None if unavailable)."""
    if not url:
        return None
    try:
        import segno

        return segno.make(url, error="m").svg_data_uri(scale=5, border=2)
    except Exception as exc:  # noqa: BLE001
        logger.info("[%s] qr render failed: %s", log_tag, exc)
        return None


def extract_nested_fields(
    data: Any,
    field_specs: Mapping[str, Tuple[Sequence[str], bool]],
    *,
    strip_underscores: bool = False,
) -> Dict[str, Optional[str]]:
    """Recursively search JSON dicts/lists for the first match of each target field.

    ``field_specs`` maps ``output_key -> (candidate_lowercased_keys, allow_int)``.
    """
    out: Dict[str, Optional[str]] = {key: None for key in field_specs}
    if data is None:
        return out

    def _walk(obj: Any) -> None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                lk = k.lower().replace("_", "") if strip_underscores else k.lower()
                for target, (names, allow_int) in field_specs.items():
                    if out[target] is None and lk in names:
                        if isinstance(v, str) or (allow_int and isinstance(v, int)):
                            out[target] = str(v)
                _walk(v)
        elif isinstance(obj, list):
            for it in obj:
                _walk(it)

    _walk(data)
    return out
