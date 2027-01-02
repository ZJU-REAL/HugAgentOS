# -*- coding: utf-8 -*-
"""Checkpoint replay, trigger decisions, persistence, and LLM orchestration."""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional

from core.agent.context import compaction as rules
from core.agent.context.budget.estimation import estimate_context_budget, should_compact
from core.chat.compaction.coordinator import CompactionCoordinator
from core.chat.compaction.history import checkpoint_covered_answer, normalize_rows
from core.chat.compaction.summary import load_base_system_prompt, summarize_without_checkpoint
from core.chat.messages import inflight
from core.foundation.config import settings as config_settings
from core.foundation.config.store import system_config
from core.foundation.db.models import ChatMessage, ChatRun
from core.foundation.db.reserved_chats import runtime_chat
from core.foundation.db.threads import run_db
from core.models.constants import AUTO_COMPACT_MAX_RATIO
from core.models.context_window import resolve_model_context_window
from core.workspace.sandbox.commands.context import append_active_completions

logger = logging.getLogger(__name__)

_TRIGGER_RATIO_MIN = 0.5
_RATIO_MEMO: Optional[tuple[float, float]] = None
_RATIO_MEMO_TTL_S = 30.0


def live_run_ids(chat_service: Any, rows: List[Any]) -> frozenset:
    """Runs referenced by in-flight markers among ``rows`` that are still live."""
    run_ids = {
        m["run_id"] for msg in rows if (m := inflight.marker(getattr(msg, "extra_data", None)))
    }
    if not run_ids:
        return frozenset()
    return frozenset(
        run_id
        for (run_id,) in chat_service.db.query(ChatRun.run_id)
        .filter(ChatRun.run_id.in_(run_ids), ChatRun.status.in_(("pending", "running")))
        .all()
    )


def rows_after_seq(
    chat_service: Any,
    chat_id: str,
    covered_seq: int,
    *,
    through_seq: Optional[int] = None,
    repair: bool = True,
) -> List[Any]:
    """Fetch rows strictly after a durable sequence watermark (pass ``repair=False`` on read paths).

    Only what :func:`normalize_rows` reads: the display columns (``tool_calls`` repeats
    every tool's full output) would double what a long chat transfers and decodes.
    """
    if repair:
        chat_service.ensure_message_sequences(chat_id)
    query = chat_service.db.query(
        ChatMessage.message_id,
        ChatMessage.role,
        ChatMessage.content,
        ChatMessage.extra_data,
        ChatMessage.model_steps,
    ).filter(ChatMessage.chat_id == chat_id, ChatMessage.chat_seq > int(covered_seq))
    if through_seq is not None:
        query = query.filter(ChatMessage.chat_seq <= int(through_seq))
    return query.order_by(ChatMessage.chat_seq).all()


def load_history(
    chat_service: Any, chat_id: str, *, through_seq: Optional[int] = None, repair: bool = True
) -> List[Dict[str, Any]]:
    """Checkpoint-aware history loading (no access check; internal/background use)."""
    ckpt = (
        chat_service.get_latest_compaction_checkpoint(chat_id)
        if config_settings.settings.compaction.enabled
        else None
    )
    replacement = list((getattr(ckpt, "extra_data", None) or {}).get("replacement_history") or [])
    rows = rows_after_seq(
        chat_service,
        chat_id,
        chat_service.checkpoint_covered_seq(ckpt),
        through_seq=through_seq,
        repair=repair,
    )
    recent = normalize_rows(
        rows, live_run_ids(chat_service, rows), covered_answer=checkpoint_covered_answer(ckpt)
    )
    return append_active_completions(chat_service.db, chat_id, replacement + recent)


def load_session_history(
    chat_service: Any, chat_id: str, user_id: str
) -> Optional[List[Dict[str, Any]]]:
    """Checkpoint-aware history loading with access check (None if missing/forbidden)."""
    access = (
        chat_service.get_runtime_session_with_access
        if runtime_chat(chat_id)
        else chat_service.get_session_with_access
    )
    if access(chat_id, user_id) is None:
        return None
    return load_history(chat_service, chat_id, repair=False)


def resolve_trigger_ratio() -> float:
    """Resolve the compaction trigger ratio shared by every phase (30s memoized)."""
    global _RATIO_MEMO
    memo = _RATIO_MEMO
    now = time.monotonic()
    if memo is not None and memo[1] > now:
        return memo[0]
    value = _read_trigger_ratio()
    _RATIO_MEMO = (value, now + _RATIO_MEMO_TTL_S)
    return value


def _read_trigger_ratio() -> float:
    fallback = config_settings.settings.compaction.trigger_ratio
    try:
        raw = (
            system_config.SystemConfigService.get_instance().get("chat.compress_in_turn_ratio")
            or ""
        ).strip()
    except Exception as exc:  # noqa: BLE001
        logger.warning("[compaction] read chat.compress_in_turn_ratio failed: %s", exc)
        return fallback
    if not raw:
        return fallback
    try:
        parsed = float(raw)
    except (TypeError, ValueError):
        logger.warning("[compaction] chat.compress_in_turn_ratio 非法(%s)，忽略", raw)
        return fallback
    if not _TRIGGER_RATIO_MIN <= parsed <= AUTO_COMPACT_MAX_RATIO:
        logger.warning("[compaction] chat.compress_in_turn_ratio 越界(%s)，忽略", raw)
        return fallback
    return parsed


def resolve_token_limit(
    context_window: Optional[int], *, ratio: Optional[float] = None
) -> Optional[int]:
    """Resolve the compaction trigger threshold in real prompt tokens."""
    cfg = config_settings.settings.compaction
    limit = cfg.token_limit if cfg.token_limit and cfg.token_limit > 0 else None
    if not context_window or context_window <= 0:
        return limit
    if limit is None:
        limit = int(context_window * (cfg.trigger_ratio if ratio is None else ratio))
    return min(limit, int(context_window * AUTO_COMPACT_MAX_RATIO))


def resolve_active_tokens(usage: Optional[Dict[str, Any]]) -> int:
    """Prefer the last model call's tokens over cumulative multi-call usage."""
    u = usage or {}
    return int(u.get("context_tokens") or u.get("total_tokens") or 0)


async def run_compaction(
    chat_id: str,
    history: Optional[List[Dict[str, Any]]] = None,
    *,
    phase: rules.CompactionPhase = rules.CompactionPhase.POST_TURN,
    budget_inputs: Optional[Dict[str, Any]] = None,
    token_limit: Optional[int] = None,
    run_id: str = "",
    hook_bus: Any = None,
) -> Optional[List[Dict[str, Any]]]:
    """Summarize, build replacement history, and persist a checkpoint."""
    return await CompactionCoordinator(chat_id, run_id=run_id, hook_bus=hook_bus).compact(
        phase=phase,
        in_memory_history=history,
        budget_inputs=budget_inputs,
        token_limit=token_limit,
    )


async def run_mid_turn_compaction(
    chat_id: str, history: List[Dict[str, Any]]
) -> Optional[List[Dict[str, Any]]]:
    """Run compaction for a ReAct step-boundary trigger."""
    if not config_settings.settings.compaction.enabled:
        return None
    if not chat_id:
        return await summarize_without_checkpoint(history)
    return await run_compaction(chat_id, history, phase=rules.CompactionPhase.MID_TURN)


async def run_post_turn_compaction(
    chat_id: str,
    *,
    budget_inputs: Optional[Dict[str, Any]] = None,
    token_limit: Optional[int] = None,
    run_id: str = "",
) -> bool:
    """Post-turn compaction: estimate the authoritative snapshot, then compact (never raises)."""
    if not config_settings.settings.compaction.enabled:
        return False
    try:
        return (
            await run_compaction(
                chat_id,
                phase=rules.CompactionPhase.POST_TURN,
                budget_inputs=budget_inputs,
                token_limit=token_limit,
                run_id=run_id,
            )
        ) is not None
    except Exception as exc:  # noqa: BLE001
        logger.warning("[compaction] run_post_turn_compaction failed chat=%s: %r", chat_id, exc)
        return False


async def maybe_run_pre_turn_compaction(
    chat_id: Optional[str],
    history: List[Dict[str, Any]],
    *,
    model_name: str,
    context_window: Optional[int] = None,
    system_prompt: Optional[str] = None,
    tool_schema: Any = None,
    provider_overhead_tokens: Optional[int] = None,
    run_id: str = "",
) -> tuple[List[Dict[str, Any]], bool]:
    """Synchronously compact history that is already over budget before a turn."""
    if not config_settings.settings.compaction.enabled or not chat_id or not history:
        return history, False
    try:
        if context_window is None:
            context_window = resolve_model_context_window(model_name or "")
        limit = resolve_token_limit(context_window, ratio=resolve_trigger_ratio())
        effective_system_prompt = (
            await run_db(load_base_system_prompt) if system_prompt is None else system_prompt
        )
        budget_estimate = estimate_context_budget(
            system_prompt=effective_system_prompt,
            tool_schema=tool_schema,
            messages=history,
            provider_overhead_tokens=provider_overhead_tokens,
        )
        if not should_compact(budget_estimate["total_estimated_tokens"], limit):
            return history, False
        logger.info(
            "[compaction] pre-turn triggered chat=%s model=%s limit=%d", chat_id, model_name, limit
        )
        replacement = await run_compaction(
            chat_id,
            phase=rules.CompactionPhase.PRE_TURN,
            budget_inputs={
                "system_prompt": effective_system_prompt,
                "tool_schema": tool_schema,
                "provider_overhead_tokens": provider_overhead_tokens,
            },
            token_limit=limit,
            run_id=run_id,
        )
        if replacement is None:
            return history, False
        in_turn = list(replacement)
        current = history[-1]
        if current.get("role") in ("user", "human"):
            last = in_turn[-1] if in_turn else {}
            if not (
                last.get("role") in ("user", "human")
                and last.get("content") == current.get("content")
                and not rules.is_summary_message(str(last.get("content") or ""))
            ):
                in_turn.append({"role": "user", "content": current.get("content")})
        return in_turn, True
    except Exception as exc:  # noqa: BLE001
        logger.warning("[compaction] pre-turn compaction failed chat=%s: %r", chat_id, exc)
        return history, False


def pop_compaction_notice(chat_service: Any, chat_id: str) -> bool:
    """Consume the one-shot pending compaction notice flag."""
    if not config_settings.settings.compaction.enabled:
        return False
    try:
        if not chat_service.has_pending_compaction_notice(chat_id):
            return False
        ckpt = chat_service.get_latest_compaction_checkpoint(chat_id)
        if ckpt is None or not (getattr(ckpt, "extra_data", None) or {}).get("notice_pending"):
            return False
        return chat_service.update_message_extra_data(ckpt.message_id, {"notice_pending": False})
    except Exception as exc:  # noqa: BLE001
        logger.debug("[compaction] pop notice failed chat=%s: %s", chat_id, exc)
        return False
