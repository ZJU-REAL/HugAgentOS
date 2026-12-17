"""Tolerant JSON extraction for model output."""
from __future__ import annotations

import json
from typing import Any, Dict, Optional


def extract_first_json_object(text: str) -> Optional[str]:
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    in_str = False
    escape = False
    for i, ch in enumerate(text[start:], start=start):
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    return None


def parse_strict_json(text: str) -> Optional[Dict[str, Any]]:
    """Parse JSON tolerantly: strips ``` fences and surrounding prose."""
    if not text:
        return None
    t = text.strip()

    if t.startswith("```"):
        lines = [l for l in t.splitlines() if not l.strip().startswith("```")]
        t = "\n".join(lines).strip()

    try:
        return json.loads(t)
    except json.JSONDecodeError:
        pass

    candidate = extract_first_json_object(t)
    if candidate:
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            return None
    return None
