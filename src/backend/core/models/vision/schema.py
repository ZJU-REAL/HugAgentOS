"""Vision Evidence v2 schema and tolerant JSON parser."""

from __future__ import annotations

import json
import re
from typing import Any, Optional

from pydantic import BaseModel, Field, field_validator


class OcrLine(BaseModel):
    text: str = ""
    language: Optional[str] = None


class Ocr(BaseModel):
    full_text: str = ""
    lines: list[OcrLine] = Field(default_factory=list)


class LayoutRegion(BaseModel):
    type: str = "unknown"
    reading_order: int = 0
    text: str = ""

    @field_validator("reading_order", mode="before")
    @classmethod
    def _coerce_order(cls, v: Any) -> int:
        try:
            return int(float(v))
        except (TypeError, ValueError):
            return 0


class Layout(BaseModel):
    regions: list[LayoutRegion] = Field(default_factory=list)


class Entity(BaseModel):
    name: str = ""
    type: str = ""
    evidence: Optional[str] = None


class Relation(BaseModel):
    subject: str = ""
    predicate: str = ""
    object: str = ""


class Semantics(BaseModel):
    scene: str = ""
    intent: Optional[str] = None
    entities: list[Entity] = Field(default_factory=list)
    relations: list[Relation] = Field(default_factory=list)


class Visual(BaseModel):
    dominant_colors: list[str] = Field(default_factory=list)
    style: Optional[str] = None
    notes: list[str] = Field(default_factory=list)


class VisionEvidence(BaseModel):
    summary: str = ""
    ocr: Ocr = Field(default_factory=Ocr)
    layout: Layout = Field(default_factory=Layout)
    semantics: Semantics = Field(default_factory=Semantics)
    visual: Visual = Field(default_factory=Visual)
    uncertainty: list[str] = Field(default_factory=list)

    def is_empty(self) -> bool:
        return not (self.summary.strip() or self.ocr.full_text.strip() or self.layout.regions)


_REGION_TYPE_HINT = (
    "A short kind for this region. Prefer a common one where it fits: title, heading, "
    "paragraph, list, table, chart, form, code, image, icon, link, nav, button, search. "
    "Any other short label is fine when none of those describe it."
)
_STR = {"type": "string"}
_STR_ARR = {"type": "array", "items": _STR}


def _obj(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": properties}
    if required is not None:
        out["required"] = required
    return out


VISION_JSON_SCHEMA: dict[str, Any] = _obj(
    {
        "summary": _STR,
        "ocr": _obj(
            {"full_text": _STR, "lines": {"type": "array", "items": _obj({"text": _STR, "language": _STR}, ["text"])}},
            ["full_text", "lines"],
        ),
        "layout": _obj(
            {
                "regions": {
                    "type": "array",
                    "items": _obj(
                        {"type": {"type": "string", "description": _REGION_TYPE_HINT}, "reading_order": {"type": "number"}, "text": _STR},
                        ["type", "reading_order", "text"],
                    ),
                }
            },
            ["regions"],
        ),
        "semantics": _obj(
            {
                "scene": _STR,
                "intent": _STR,
                "entities": {"type": "array", "items": _obj({"name": _STR, "type": _STR, "evidence": _STR}, ["name", "type"])},
                "relations": {"type": "array", "items": _obj({"subject": _STR, "predicate": _STR, "object": _STR}, ["subject", "predicate", "object"])},
            },
            ["scene", "entities"],
        ),
        "visual": _obj({"dominant_colors": _STR_ARR, "style": _STR, "notes": _STR_ARR}),
        "uncertainty": _STR_ARR,
    },
    ["summary", "ocr", "layout", "semantics", "visual", "uncertainty"],
)

_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.IGNORECASE)


def _strip_fences(text: str) -> str:
    return _FENCE_RE.sub("", text.strip()).strip()


def _extract_json_object(text: str) -> Optional[str]:
    start = text.find("{")
    if start < 0:
        return None
    depth, in_str, escaped = 0, False, False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return None


def _prune_nulls(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _prune_nulls(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [_prune_nulls(v) for v in value if v is not None]
    return value


def parse_evidence(raw: str) -> Optional[VisionEvidence]:
    """Parse raw model output into VisionEvidence, or return None on failure."""
    if not raw or not raw.strip():
        return None
    candidate = _strip_fences(raw)
    payload: Any = None
    for text in (candidate, _extract_json_object(candidate) or ""):
        if not text:
            continue
        try:
            payload = json.loads(text)
            break
        except json.JSONDecodeError:
            continue
    if not isinstance(payload, dict):
        return None
    try:
        return VisionEvidence.model_validate(_prune_nulls(payload))
    except Exception:  # noqa: BLE001
        return None
