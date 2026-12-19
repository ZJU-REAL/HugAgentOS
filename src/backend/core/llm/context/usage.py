"""Authoritative user-facing context-usage snapshots."""

from __future__ import annotations

import math
import time
from typing import Any, Dict, Mapping

from core.llm.constants import (
    CONTEXT_USAGE_SCHEMA_VERSION, KIND_ATTACHMENT, KIND_IDENTITY, KIND_MEMORY, KIND_PROJECT,
    KIND_REMINDER, KIND_SYSTEM_RULE, KIND_THINKING, TOOL_KINDS, VISIBILITY_MANIFEST_ONLY,
)

BREAKDOWN_KEYS = ("messages", "tools", "thinking", "files", "system", "input")
_SYSTEM_KINDS = {KIND_SYSTEM_RULE, KIND_IDENTITY, KIND_PROJECT, "reference", KIND_MEMORY, KIND_REMINDER}


def _non_negative(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _empty_breakdown() -> Dict[str, int]:
    return {key: 0 for key in BREAKDOWN_KEYS}


def _manifest_breakdown(manifest: Mapping[str, Any]) -> Dict[str, int]:
    breakdown = _empty_breakdown()
    included = manifest.get("included") if isinstance(manifest.get("included"), list) else []
    for item in included:
        if not isinstance(item, Mapping) or item.get("visibility") == VISIBILITY_MANIFEST_ONLY:
            continue
        tokens = _non_negative(item.get("final_tokens", item.get("token_estimate")))
        kind = str(item.get("kind") or "")
        bucket = (
            "tools" if kind in TOOL_KINDS else
            "thinking" if kind == KIND_THINKING else
            "files" if kind == KIND_ATTACHMENT else
            "system" if kind in _SYSTEM_KINDS else
            "messages"
        )
        breakdown[bucket] += tokens
    if isinstance(details := manifest.get("budget_details"), Mapping):
        breakdown["system"] += _non_negative(details.get("tool_reserve_tokens"))
    return breakdown


def _reconcile_breakdown(breakdown: Mapping[str, Any], target: int) -> Dict[str, int]:
    target = _non_negative(target)
    raw = {k: _non_negative(breakdown.get(k)) for k in BREAKDOWN_KEYS}
    raw_total = sum(raw.values())
    if target == 0:
        return _empty_breakdown()
    if raw_total == 0:
        raw["system"] = target
        return raw
    scaled = {k: (raw[k] * target) / raw_total for k in BREAKDOWN_KEYS}
    result = {k: math.floor(scaled[k]) for k in BREAKDOWN_KEYS}
    order = sorted(BREAKDOWN_KEYS, key=lambda k: (scaled[k] - result[k], raw[k], k), reverse=True)
    for k in order[: target - sum(result.values())]:
        result[k] += 1
    return result


def _agent_metadata(agent: Any, manifest: Mapping[str, Any]) -> tuple[int, str, str]:
    model, state, details = getattr(agent, "model", None), getattr(agent, "state", None), manifest.get("budget_details")
    context_window = _non_negative(getattr(model, "context_size", 0))
    if context_window <= 0 and isinstance(details, Mapping):
        context_window = _non_negative(details.get("context_window"))
    model_name = str(getattr(model, "model", None) or getattr(model, "model_name", None) or getattr(state, "model_name", None) or "")
    provider_id = str(getattr(model, "resolved_model_provider_id", "") or getattr(state, "model_provider_id", "") or "")
    return context_window, model_name, provider_id


def _snapshot(
    *, source: str, exact: bool, used: int, prompt: int, completion: int,
    context_window: int, model_name: str, model_provider_id: str, model_call_index: int,
    breakdown_source: str, breakdown: Dict[str, int], history: Dict[str, Any],
) -> Dict[str, Any]:
    return {
        "schema_version": CONTEXT_USAGE_SCHEMA_VERSION,
        "captured_at_ms": time.time_ns() // 1_000_000,
        "source": source, "exact": exact, "used_tokens": used,
        "prompt_tokens": prompt, "completion_tokens": completion,
        "context_window": context_window, "model_name": model_name,
        "model_provider_id": model_provider_id, "model_call_index": model_call_index,
        "breakdown_source": breakdown_source, "breakdown": breakdown, "history": history,
    }


def build_context_usage_snapshot(
    agent: Any, *, prompt_tokens: int, completion_tokens: int, model_call_index: int,
) -> Dict[str, Any]:
    manifest = getattr(agent, "request_context_manifest", None)
    manifest = manifest if isinstance(manifest, Mapping) else {}
    context_window, model_name, provider_id = _agent_metadata(agent, manifest)
    prompt, completion = _non_negative(prompt_tokens), _non_negative(completion_tokens)
    exact = prompt > 0
    breakdown = _manifest_breakdown(manifest)
    prompt_breakdown = _reconcile_breakdown(breakdown, prompt) if exact else breakdown
    if not exact:
        prompt = sum(breakdown.values())
    prompt_breakdown["messages"] += completion
    return _snapshot(
        source="provider" if exact else "backend_estimate", exact=exact,
        used=prompt + completion, prompt=prompt, completion=completion,
        context_window=context_window, model_name=model_name, model_provider_id=provider_id,
        model_call_index=max(0, int(model_call_index or 0)),
        breakdown_source="assembler_estimate", breakdown=prompt_breakdown,
        history={
            "protected_units": _non_negative(manifest.get("protected_units")),
            "cut_units": _non_negative(manifest.get("cut_units")),
            "pruned_items": _non_negative(manifest.get("pruned_items")),
            "over_budget": bool(manifest.get("over_budget")),
        },
    )


def build_compaction_context_usage(
    estimate: Mapping[str, Any], *, context_window: int, model_name: str = "", model_provider_id: str = "",
) -> Dict[str, Any]:
    breakdown = _empty_breakdown()
    breakdown.update({
        "messages": _non_negative(estimate.get("message_tokens")),
        "system": (
            _non_negative(estimate.get("system_prompt_tokens"))
            + _non_negative(estimate.get("tool_schema_tokens"))
            + _non_negative(estimate.get("provider_overhead_tokens"))
        ),
    })
    used = sum(breakdown.values())
    return _snapshot(
        source="compaction_estimate", exact=False, used=used, prompt=used, completion=0,
        context_window=_non_negative(context_window), model_name=str(model_name or ""),
        model_provider_id=str(model_provider_id or ""), model_call_index=0,
        breakdown_source="compaction_estimate", breakdown=breakdown,
        history={"protected_units": 0, "cut_units": 0, "pruned_items": 0, "over_budget": False},
    )


__all__ = ["BREAKDOWN_KEYS", "build_compaction_context_usage", "build_context_usage_snapshot"]
