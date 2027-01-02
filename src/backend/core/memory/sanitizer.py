"""Sensitive-data sanitization gate with hardcoded defaults and DB rule overrides."""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from threading import Lock
from typing import Optional, Pattern

from core.foundation.db import engine as db_engine
from core.foundation.db.models import MemorySanitizerRule
from core.foundation.infra.failures import record_best_effort_failure

logger = logging.getLogger(__name__)

REDACT_PATTERNS: dict[str, Pattern[str]] = {
    "id_card":      re.compile(r"(?<!\d)[1-9]\d{14}(?:\d{2}[\dXx])?(?!\d)"),
    "phone_cn":     re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),
    "email":        re.compile(r"[A-Za-z0-9_.+-]+@[A-Za-z0-9-]+\.[A-Za-z0-9.-]+"),
    "bank_card":    re.compile(r"(?<!\d)\d{16,19}(?!\d)"),
    "api_key":      re.compile(r"(?:sk-|Bearer\s+)[A-Za-z0-9_\-]{20,}"),
    "jwt":          re.compile(r"eyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+"),
    "doc_no":       re.compile(r"[\u4e00-\u9fa5]{2,4}〔\d{4}〕\d+号"),
    "gov_serial":   re.compile(r"[\u4e00-\u9fa5]{2,8}[字发]〔\d{4}〕\d+"),
    "customer_id":  re.compile(r"(?:CUST|CID)[-_]?\d{4,}"),
    "internal_url": re.compile(r"https?://[\w.-]*\.(?:internal|corp|intra)\b"),
}

CLASSIFIED_TERMS: tuple[str, ...] = (
    "机密", "秘密", "绝密", "内部资料", "内部文件",
    "Confidential", "Restricted", "NDA", "内部限阅",
)

_RULES_CACHE_TTL = 300


@dataclass(frozen=True)
class SanitizeResult:
    """Sanitization result (`text=None, reject=True` on classified hit)."""

    text: Optional[str]
    hits: list[str] = field(default_factory=list)
    reject: bool = False


def _load_rules_with_db_overrides() -> tuple[dict[str, Pattern[str]], tuple[str, ...]]:
    now = time.time()
    state = process_state()
    with state.rules_lock:
        cache = state.rules_cache
        if cache["patterns"] is not None and now - cache["loaded_at"] < _RULES_CACHE_TTL:
            return cache["patterns"], cache["classified"]

    patterns = dict(REDACT_PATTERNS)
    classified = list(CLASSIFIED_TERMS)
    try:
        with db_engine.SessionLocal() as session:
            for r in session.query(MemorySanitizerRule).filter(MemorySanitizerRule.enabled == True).all():  # noqa: E712
                if r.rule_type == "redact":
                    try:
                        patterns[r.name or f"db_{r.id}"] = re.compile(r.pattern)
                    except re.error as exc:
                        logger.warning("[sanitizer] invalid db redact pattern id=%s: %s", r.id, exc)
                elif r.rule_type == "classified":
                    classified.append(r.pattern)
                elif r.rule_type == "disable_redact":
                    patterns.pop(r.name, None)
                elif r.rule_type == "disable_classified" and r.pattern in classified:
                    classified.remove(r.pattern)
    except Exception as exc:
        logger.debug("[sanitizer] DB overrides unavailable, using hardcoded only: %s", exc)

    result_classified = tuple(classified)
    with state.rules_lock:
        state.rules_cache.update(patterns=patterns, classified=result_classified, loaded_at=now)
    return patterns, result_classified


def sanitize(text: str) -> SanitizeResult:
    """Reject classified terms and redact matching PII/secret patterns."""
    if text is None:
        return SanitizeResult(text="", hits=[], reject=False)

    patterns, classified_terms = _load_rules_with_db_overrides()
    for term in classified_terms:
        if term in text:
            return SanitizeResult(text=None, hits=[f"classified:{term}"], reject=True)

    hits: list[str] = []
    cleaned = text
    for name, pat in patterns.items():
        if pat.search(cleaned):
            hits.append(name)
            cleaned = pat.sub(f"[REDACTED:{name}]", cleaned)
    return SanitizeResult(text=cleaned, hits=hits, reject=False)


def sanitized_preview(text: str, *, max_chars: int) -> str:
    """A bounded one-line excerpt fit to be stored next to a memory reference or a trace."""
    collapsed = " ".join((text or "").split())
    if not collapsed:
        return ""
    try:
        result = sanitize(collapsed)
        if result.reject:
            return "[REDACTED]"
        collapsed = result.text or collapsed
    except Exception as fallback_error:
        record_best_effort_failure("core.memory.preview:sanitized_preview", fallback_error)
    return collapsed[:max_chars]


@dataclass
class SanitizerState:
    rules_cache: dict = field(default_factory=lambda: {"patterns": None, "classified": None, "loaded_at": 0.0})
    rules_lock: object = field(default_factory=Lock)


_STATE = SanitizerState()


def process_state() -> SanitizerState:
    return _STATE
