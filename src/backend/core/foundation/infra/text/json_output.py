"""Find and parse the JSON in a model's answer, whatever fences and prose surround it."""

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


def _object_spans(s: str) -> Iterator[str]:
    """Balanced ``{...}`` spans in order of appearance; braces inside strings do not count."""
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
                yield s[start : i + 1]


def json_object_spans(s: str) -> List[str]:
    """Every balanced ``{...}`` span in ``s``."""
    return list(_object_spans(s))


def extract_first_json_object(text: str) -> Optional[str]:
    """The object that opens at the first ``{``; quotes in the prose before it are ignored."""
    start = text.find("{")
    return next(_object_spans(text[start:]), None) if start >= 0 else None


def parse_strict_json(text: str) -> Optional[Dict[str, Any]]:
    """The whole answer as JSON once its ``` fence lines are dropped, else its first object."""
    if not text:
        return None
    t = text.strip()
    if t.startswith("```"):
        t = "\n".join(line for line in t.splitlines() if not line.strip().startswith("```")).strip()
    for candidate in (t, extract_first_json_object(t)):
        try:
            if candidate:
                return json.loads(candidate)
        except json.JSONDecodeError:
            continue
    return None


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
