"""Summary model calls and bounded context-overflow recovery."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict, List, Optional

import httpx
from core.agent.context import compaction as rules
from core.chat.compaction.progress import finish_progress, start_progress
from core.chat.side_call_usage import record_side_call
from core.foundation.config import settings as config_settings
from core.foundation.db.threads import run_db
from core.foundation.harness.usage import attempt_status_for_exception
from core.foundation.infra.failures import record_best_effort_failure
from core.models.completions.endpoint import Endpoint, build_request, parse_response
from core.models.config import ModelConfigService
from core.models.context_window import resolve_model_context_window, usable_context_window
from core.models.probing.thinking_off import settle_endpoint
from core.models.usage import CURRENT_MODEL_USAGE
from prompts import prompt_config, prompt_runtime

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
    try:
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
        text = rules.render_content_for_summary(m.get("content"))
        if text:
            flat.append(
                {
                    "role": role if role in ("user", "assistant", "system") else "user",
                    "content": text,
                }
            )
    return flat


def load_base_system_prompt() -> str:
    try:
        return prompt_runtime.build_system_prompt(prompt_config.load_prompt_config()) or ""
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


def _trim_to_window(messages: List[Dict[str, Any]], model: str, droppable_start: int) -> None:
    """Drop the oldest messages until the request fits the model, keeping the last two."""
    try:
        window = resolve_model_context_window(model)
    except Exception:  # noqa: BLE001
        window = None
    if not window or window <= 0:
        return
    budget = usable_context_window(window)
    message_tokens = [rules.approx_token_count(m.get("content") or "") for m in messages]
    total, cut = sum(message_tokens), droppable_start
    while len(messages) - cut > 2 and total > budget:
        total -= message_tokens[cut]
        cut += 1
    del messages[droppable_start:cut]
    if cut > droppable_start:
        logger.info(
            "[compaction] summarizer input pre-trimmed: dropped %d oldest (budget=%d)",
            cut - droppable_start,
            budget,
        )


class _AttemptLog:
    """Books every request of one summary, each retry linked to the attempt before it."""

    def __init__(self, endpoint: Endpoint):
        self._endpoint = endpoint
        self._context = CURRENT_MODEL_USAGE.get()
        self._previous: Optional[int] = None

    async def record(self, response=None, *, status: str, started: float) -> None:
        if self._context is None:
            return
        payload = response.json() if response is not None and response.status_code == 200 else {}
        try:
            self._previous = await record_side_call(
                self._context.recorder,
                self._endpoint,
                run_id=self._context.run_id,
                status=status,
                started=started,
                usage=payload.get("usage") if isinstance(payload, dict) else None,
                metadata={
                    "source": "compaction",
                    "http_status": getattr(response, "status_code", None),
                },
                retry_of=self._previous,
            )
        except Exception as fallback_error:  # noqa: BLE001
            record_best_effort_failure(
                "core.chat.compaction.summary:record_attempt", fallback_error
            )


async def summarize(history: List[Dict[str, Any]], *, timeout: int) -> Optional[str]:
    """Summarize history with pre-trimming and reactive context-overflow retries."""
    endpoint = _resolve_summarizer_model()
    if endpoint is None:
        logger.warning("[compaction] no summarizer model resolved")
        return None
    # Summaries want no thinking; how this endpoint turns it off is settled once.
    endpoint = await settle_endpoint(endpoint, wait_s=timeout)

    messages = _flatten_for_summary(history)
    base_prompt = await run_db(load_base_system_prompt)
    if base_prompt:
        messages.insert(0, {"role": "system", "content": base_prompt})
    messages.append({"role": "user", "content": rules.SUMMARIZATION_PROMPT})
    droppable_start = 1 if base_prompt else 0
    _trim_to_window(messages, endpoint.model_name, droppable_start)

    attempts = _AttemptLog(endpoint)
    for attempt in range(_SUMMARIZE_MAX_ATTEMPTS):
        started = time.monotonic()
        endpoint_url, headers, req = build_request(endpoint, messages, temperature=0.3)
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(endpoint_url, headers=headers, json=req)
        except asyncio.CancelledError:
            await attempts.record(status="cancelled", started=started)
            raise
        except Exception as exc:  # noqa: BLE001
            await attempts.record(status=attempt_status_for_exception(exc), started=started)
            logger.warning("[compaction] summarize failed: %r", exc)
            return None

        if resp.status_code == 200:
            await attempts.record(resp, status="success", started=started)
            return parse_response(endpoint, resp.json()).text or None

        body = resp.text[:500]
        await attempts.record(resp, status="failed", started=started)
        droppable = len(messages) - droppable_start - 1
        if _looks_like_context_error(resp.status_code, body) and droppable > 1:
            drop_n = max(1, droppable // 5)
            del messages[droppable_start : droppable_start + drop_n]
            logger.info(
                "[compaction] summarizer context exceeded, dropped %d oldest, retry %d/%d",
                drop_n,
                attempt + 1,
                _SUMMARIZE_MAX_ATTEMPTS,
            )
            continue

        logger.warning("[compaction] summarizer API %s: %s", resp.status_code, body[:200])
        return None

    logger.warning(
        "[compaction] summarizer still over context after %d trims", _SUMMARIZE_MAX_ATTEMPTS
    )
    return None


async def summarize_without_checkpoint(
    history: List[Dict[str, Any]], *, chat_id: str = "", run_id: str = ""
) -> Optional[List[Dict[str, Any]]]:
    """Summarize and return a replacement history without writing a DB checkpoint."""
    cfg = config_settings.settings.compaction
    older, recent = rules.split_history_for_compaction(
        history, keep_recent_tokens=cfg.keep_recent_tokens
    )
    if not older:
        return None
    progress = await start_progress(chat_id, run_id, "mid_turn") if chat_id else None
    summary = None
    try:
        summary = await summarize(older, timeout=cfg.summarize_timeout_s)
        return (
            rules.build_compacted_history(rules.format_summary_text(summary), recent)
            if summary
            else None
        )
    finally:
        if progress is not None:
            task = asyncio.current_task()
            status = (
                "completed"
                if summary
                else "interrupted" if task and task.cancelling() else "failed"
            )
            await finish_progress(progress, status)
