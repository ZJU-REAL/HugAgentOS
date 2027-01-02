"""Book the model calls a chat makes beside its answer: summaries and follow-up questions."""

from __future__ import annotations

import time
from typing import Any, Mapping, Optional

from core.foundation.harness.usage import AttemptUsage, UsageAttempt, record_usage_safely
from core.models.completions.endpoint import Endpoint


async def record_side_call(
    recorder: Any,
    endpoint: Endpoint,
    *,
    run_id: str,
    status: str,
    started: float,
    usage: Optional[Mapping[str, Any]] = None,
    metadata: Mapping[str, Any],
    retry_of: Optional[int] = None,
) -> int:
    """Record one attempt that began at the monotonic time *started*; returns its sequence."""
    usage = usage if isinstance(usage, Mapping) else {}
    details = usage.get("prompt_tokens_details")
    cached = details.get("cached_tokens") if isinstance(details, Mapping) else None
    recorded = await record_usage_safely(
        recorder,
        UsageAttempt(
            run_id=run_id,
            kind="model",
            operation_name=endpoint.model_name,
            provider=endpoint.provider or "unknown",
            model=endpoint.model_name,
            status=status,
            retry_of=retry_of,
            latency_ms=int((time.monotonic() - started) * 1_000),
            usage=AttemptUsage(
                prompt_tokens=int(usage.get("prompt_tokens") or 0),
                completion_tokens=int(usage.get("completion_tokens") or 0),
                cache_read_tokens=int(usage.get("cache_read_tokens") or cached or 0),
                cache_write_tokens=int(usage.get("cache_write_tokens") or 0),
            ),
            metadata=dict(metadata),
        ),
    )
    return recorded.attempt_seq
