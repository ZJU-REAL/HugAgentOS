"""Parse structured model output with the existing fenced/prose fallbacks."""

import json
import re
from typing import Any, Dict, Iterator, List, Optional


def json_candidates(text: str, *, include_array: bool = False) -> Iterator[str]:
    """Yield candidate JSON substrings: raw text, fenced block, ``{...}`` span, and optionally ``[...]``."""
    if not text:
        return
    yield text.strip()
    m = re.search(r"```(?:json)?\s*\n?(.*?)\n?```", text, re.DOTALL)
    if m:
        yield m.group(1).strip()
    s, e = text.find("{"), text.rfind("}")
    if s != -1 and e != -1 and e > s:
        yield text[s : e + 1]
    if include_array:
        s, e = text.find("["), text.rfind("]")
        if s != -1 and e != -1 and e > s:
            yield text[s : e + 1]


_json_candidates = json_candidates


def json_object_spans(s: str) -> List[str]:
    """Every balanced ``{...}`` span in ``s``, in order of appearance (brace-counted)."""
    spans: List[str] = []
    depth = 0
    start = -1
    in_string = False
    escaped = False
    for i, ch in enumerate(s):
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}" and depth > 0:
            depth -= 1
            if depth == 0 and start >= 0:
                spans.append(s[start : i + 1])
    return spans


def parse_json_array_lenient(text: str) -> Optional[List[Any]]:
    for c in json_candidates(text, include_array=True):
        try:
            obj = json.loads(c)
            if isinstance(obj, list):
                return obj
        except (json.JSONDecodeError, ValueError):
            continue
    return None


def parse_json_lenient(text: str) -> Optional[Dict[str, Any]]:
    """Three-level lenient parsing (object), following plan_mode._parse_plan_json."""
    for candidate in json_candidates(text):
        try:
            obj = json.loads(candidate)
            if isinstance(obj, dict):
                return obj
        except (json.JSONDecodeError, ValueError):
            continue
    return None
