"""Summary model calls and bounded context-overflow recovery."""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict, List, Optional

import httpx
from core.db.threads import run_db
from core.llm.context import compaction as C
from core.models.context_window import resolve_model_context_window, usable_context_window

logger = logging.getLogger(__name__)

_SUMMARIZE_MAX_ATTEMPTS = 5
_CTX_ERROR_MARKERS = (
    "context length",
    "context_length",
    "maximum context",
    "context window",
    "too long",
    "token limit",
    "tokens exceed",
)


def _resolve_summarizer_model():
    from core.models.completions.single_turn import Endpoint

    try:
        from core.models.config import ModelConfigService

        c = ModelConfigService.get_instance().resolve("main_agent")
        if c and c.base_url and c.api_key and c.model_name:
            return Endpoint.from_resolved(c)
    except Exception as exc:  # noqa: BLE001
        logger.debug("[compaction] model config unavailable: %s", exc)
    return None


def _flatten_for_summary(history: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    flat: List[Dict[str, str]] = []
    for m in history:
        role = m.get("role", "user")
        text = C.render_content_for_summary(m.get("content"))
        if text:
            flat.append({"role": role if role in ("user", "assistant", "system") else "user", "content": text})
    return flat


def _load_base_system_prompt() -> str:
    try:
        from prompts.prompt_config import load_prompt_config
        from prompts.prompt_runtime import build_system_prompt

        return build_system_prompt(load_prompt_config()) or ""
    except Exception as exc:  # noqa: BLE001
        logger.debug("[compaction] base system prompt unavailable: %s", exc)
        return ""


def _looks_like_context_error(status_code: int, body: str) -> bool:
    if status_code == 413:
        return True
    if status_code != 400:
        return False
    lowered = (body or "").lower()
    return any(m in lowered for m in _CTX_ERROR_MARKERS)


async def _summarize(history: List[Dict[str, Any]], *, timeout: int) -> Optional[str]:
    """Summarize history with pre-trimming and reactive context-overflow retries."""
    endpoint = _resolve_summarizer_model()
    if endpoint is None:
        logger.warning("[compaction] no summarizer model resolved")
        return None
    from core.models.thinking_off import settle_endpoint

    # Summaries want no thinking; how this endpoint turns it off is settled once.
    endpoint = await settle_endpoint(endpoint, wait_s=timeout)
    model, provider = endpoint.model_name, endpoint.provider

    messages = _flatten_for_summary(history)
    base_prompt = await run_db(_load_base_system_prompt)
    if base_prompt:
        messages.insert(0, {"role": "system", "content": base_prompt})
    messages.append({"role": "user", "content": C.SUMMARIZATION_PROMPT})
    droppable_start = 1 if base_prompt else 0

    try:
        window = resolve_model_context_window(model)
    except Exception:  # noqa: BLE001
        window = None
    if window and window > 0:
        budget = usable_context_window(window)
        message_tokens = [C.approx_token_count(m.get("content") or "") for m in messages]
        total, cut = sum(message_tokens), droppable_start
        while len(messages) - cut > 2 and total > budget:
            total -= message_tokens[cut]
            cut += 1
        del messages[droppable_start:cut]
        if cut > droppable_start:
            logger.info("[compaction] summarizer input pre-trimmed: dropped %d oldest (budget=%d)", cut - droppable_start, budget)

    from core.models.completions.single_turn import build_request, parse_response
    from core.models.usage import CURRENT_MODEL_USAGE

    usage_context = CURRENT_MODEL_USAGE.get()
    previous_attempt_seq = None

    async def record_attempt(resp=None, *, status: str, started: float) -> None:
        nonlocal previous_attempt_seq
        if usage_context is None:
            return
        from core.harness.usage import AttemptUsage, UsageAttempt, record_usage_safely

        payload = resp.json() if resp is not None and resp.status_code == 200 else {}
        usage = payload.get("usage") if isinstance(payload, dict) else {}
        usage = usage if isinstance(usage, dict) else {}
        details = usage.get("prompt_tokens_details")
        details = details if isinstance(details, dict) else {}
        try:
            recorded = await record_usage_safely(
                usage_context.recorder,
                UsageAttempt(
                    run_id=usage_context.run_id,
                    kind="model",
                    operation_name=model,
                    provider=provider or "unknown",
                    model=model,
                    status=status,
                    retry_of=previous_attempt_seq,
                    latency_ms=int((time.monotonic() - started) * 1_000),
                    usage=AttemptUsage(
                        prompt_tokens=int(usage.get("prompt_tokens") or 0),
                        completion_tokens=int(usage.get("completion_tokens") or 0),
                        cache_read_tokens=int(usage.get("cache_read_tokens") or details.get("cached_tokens") or 0),
                        cache_write_tokens=int(usage.get("cache_write_tokens") or 0),
                    ),
                    metadata={"source": "compaction", "http_status": getattr(resp, "status_code", None)},
                ),
            )
            previous_attempt_seq = recorded.attempt_seq
        except Exception as fallback_error:  # noqa: BLE001
            from core.infra.failures import record_best_effort_failure

            record_best_effort_failure("core.chat.compaction.summary:record_attempt", fallback_error)

    for attempt in range(_SUMMARIZE_MAX_ATTEMPTS):
        started = time.monotonic()
        endpoint_url, headers, req = build_request(endpoint, messages, temperature=0.3)
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(endpoint_url, headers=headers, json=req)
        except asyncio.CancelledError:
            await record_attempt(status="cancelled", started=started)
            raise
        except Exception as exc:  # noqa: BLE001
            from core.harness.usage import attempt_status_for_exception

            await record_attempt(status=attempt_status_for_exception(exc), started=started)
            logger.warning("[compaction] summarize failed: %r", exc)
            return None

        if resp.status_code == 200:
            await record_attempt(resp, status="success", started=started)
            return parse_response(endpoint, resp.json()).text or None

        body = resp.text[:500]
        await record_attempt(resp, status="failed", started=started)
        droppable = len(messages) - droppable_start - 1
        if _looks_like_context_error(resp.status_code, body) and droppable > 1:
            drop_n = max(1, droppable // 5)
            del messages[droppable_start : droppable_start + drop_n]
            logger.info("[compaction] summarizer context exceeded, dropped %d oldest, retry %d/%d", drop_n, attempt + 1, _SUMMARIZE_MAX_ATTEMPTS)
            continue

        logger.warning("[compaction] summarizer API %s: %s", resp.status_code, body[:200])
        return None

    logger.warning("[compaction] summarizer still over context after %d trims", _SUMMARIZE_MAX_ATTEMPTS)
    return None


async def summarize_without_checkpoint(
    history: List[Dict[str, Any]], *, chat_id: str = "", run_id: str = ""
) -> Optional[List[Dict[str, Any]]]:
    """Summarize and return a replacement history without writing a DB checkpoint."""
    from core.chat.compaction.progress import finish_progress, start_progress
    from core.config.settings import settings

    cfg = settings.compaction
    older, recent = C.split_history_for_compaction(history, keep_recent_tokens=cfg.keep_recent_tokens)
    if not older:
        return None
    progress = await start_progress(chat_id, run_id, "mid_turn") if chat_id else None
    summary = None
    try:
        summary = await _summarize(older, timeout=cfg.summarize_timeout_s)
        return C.build_compacted_history(C.format_summary_text(summary), recent) if summary else None
    finally:
        if progress is not None:
            task = asyncio.current_task()
            status = "completed" if summary else "interrupted" if task and task.cancelling() else "failed"
            await finish_progress(progress, status)
