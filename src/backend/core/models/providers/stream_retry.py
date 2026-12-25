"""Bounded retries before the first delivered model event."""

from __future__ import annotations

import logging
from datetime import datetime
from time import monotonic as _monotonic, perf_counter as _perf_counter

from core.models.admission import check_request_admission

logger = logging.getLogger(__name__)


def _is_retryable_stream_start_error(exc: BaseException) -> bool:
    """Whether a pre-first-event failure may be answered by one bounded retry."""
    import openai

    if isinstance(exc, (openai.APIConnectionError, openai.RateLimitError, openai.InternalServerError)):
        return True
    if isinstance(exc, openai.APIStatusError):
        return False
    return type(exc) is openai.APIError


async def _stream_with_bounded_retry(
    model, *, reissue, parse, model_name: str, start_datetime: datetime, response, request_started: float,
):
    """Yield the parsed stream, re-issuing once if it fails before its first event."""
    gen = parse(start_datetime, response)
    _t_wait = _perf_counter()
    try:
        first = await gen.__anext__()
    except StopAsyncIteration:
        return
    except Exception as exc:  # noqa: BLE001
        if not _is_retryable_stream_start_error(exc):
            raise
        from core.models.usage import note_provider_retry_started, record_provider_failure

        await record_provider_failure(
            model, model_name, exc, started=request_started,
            provider=model.provider_id, metadata={"fallback": "stream_start_retry"},
        )
        logger.warning("Model %s stream failed before its first event (%s); retrying once", model_name, type(exc).__name__)
        retry_started = _monotonic()
        note_provider_retry_started(model, model_name, retry_started)
        try:
            check_request_admission()
            gen = parse(datetime.now(), await reissue())
            _t_wait = _perf_counter()
            first = await gen.__anext__()
        except StopAsyncIteration:
            return
        except Exception as retry_exc:  # noqa: BLE001
            await record_provider_failure(
                model, model_name, retry_exc, started=retry_started,
                provider=model.provider_id, metadata={"fallback": "stream_start_retry_failed"},
            )
            raise

    _t_first = _perf_counter()
    _events, _t_prev, _max_gap = 1, _t_first, 0.0
    try:
        yield first
        async for item in gen:
            _now = _perf_counter()
            _max_gap = max(_max_gap, _now - _t_prev)
            _t_prev = _now
            _events += 1
            yield item
    finally:
        _span = _t_prev - _t_first
        logger.info(
            "[wire] stream model=%s first_event=%.0fms events=%d span=%.0fms rate=%.1f/s max_gap=%.0fms",
            model_name, (_t_first - _t_wait) * 1000, _events, _span * 1000,
            (_events - 1) / _span if _span > 0 else 0.0, _max_gap * 1000,
        )
