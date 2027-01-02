"""Physical-attempt usage contracts shared by models, tools and hooks."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Protocol

from core.foundation.harness.observation_writer import observation_writer


@dataclass(frozen=True)
class AttemptUsage:
    """Token counters reported by one physical attempt, never cumulative."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        # Provider cache counters describe subdivisions of the input tokens;
        # adding them again would double count usage and inflate billing.
        return int(self.prompt_tokens) + int(self.completion_tokens)


@dataclass(frozen=True)
class UsageAttempt:
    """One immutable model/tool/hook execution fact."""

    run_id: str
    kind: str
    operation_name: str
    status: str
    latency_ms: int
    provider: str = ""
    model: str = ""
    effect_id: str = ""
    retry_of: int | None = None
    usage: AttemptUsage = field(default_factory=AttemptUsage)
    metadata: Mapping[str, Any] = field(default_factory=dict)
    attempt_seq: int | None = None


class UsageRecorder(Protocol):
    """Minimal recorder seam used by the framework-neutral HookBus."""

    def record_attempt(self, attempt: UsageAttempt) -> UsageAttempt:
        """Append one attempt and return it with its allocated sequence."""


def record_attempt_batch(recorder: UsageRecorder, attempts: Sequence[UsageAttempt]) -> tuple[UsageAttempt, ...]:
    batch = getattr(recorder, "record_attempts", None)
    if batch is not None:
        return tuple(batch(attempts))
    return tuple(recorder.record_attempt(attempt) for attempt in attempts)


def attempt_status_for_exception(exc: BaseException) -> str:
    """Classify provider/library timeout types without importing each SDK."""
    name = type(exc).__name__.lower()
    return "timeout" if isinstance(exc, TimeoutError) or "timeout" in name else "failed"


async def record_attempts_safely(
    recorder: UsageRecorder,
    attempts: Sequence[UsageAttempt],
    *,
    timeout_ms: int = 1_000,
) -> tuple[UsageAttempt, ...] | None:
    """Bound observability I/O so it cannot become an execution dependency.

    All attempts go to the recorder in one call, so batching recorders write
    them in one transaction.
    """
    if not attempts:
        return ()
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(record_attempt_batch, recorder, tuple(attempts)),
            timeout=max(1, int(timeout_ms)) / 1_000,
        )
    except Exception:  # noqa: BLE001
        return None


async def record_tool_usage(recorder: UsageRecorder, attempt: UsageAttempt) -> None:
    """Record a tool attempt without holding up its result.

    Only a failed attempt is looked up again (a retry links to it), so only that
    one is written before the call returns; a finished one joins the background
    batch. The effect ledger, not this row, is the authority on what ran.
    """
    if attempt.status == "success":
        observation_writer().submit(recorder, record_attempt_batch, attempt.run_id, (attempt,))
        return
    await record_usage_safely(recorder, attempt)


async def record_usage_safely(
    recorder: UsageRecorder,
    attempt: UsageAttempt,
    *,
    timeout_ms: int = 1_000,
) -> UsageAttempt | None:
    recorded = await record_attempts_safely(recorder, (attempt,), timeout_ms=timeout_ms)
    return recorded[0] if recorded else None


class MemoryUsageRecorder:
    """Thread-safe append-only recorder for unit tests and embedded runtimes."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._rows: dict[str, list[UsageAttempt]] = {}

    def record_attempt(self, attempt: UsageAttempt) -> UsageAttempt:
        with self._lock:
            rows = self._rows.setdefault(attempt.run_id, [])
            recorded = replace(attempt, attempt_seq=len(rows) + 1)
            rows.append(recorded)
            return recorded

    def record_attempts(self, attempts: Sequence[UsageAttempt]) -> tuple[UsageAttempt, ...]:
        with self._lock:
            return tuple(self.record_attempt(attempt) for attempt in attempts)

    def attempts(self, run_id: str) -> tuple[UsageAttempt, ...]:
        with self._lock:
            return tuple(self._rows.get(run_id, ()))

    def aggregate(self, run_id: str) -> dict[str, int]:
        rows = self.attempts(run_id)
        return {
            "attempt_count": len(rows),
            "failed_attempts": sum(row.status != "success" for row in rows),
            "prompt_tokens": sum(row.usage.prompt_tokens for row in rows),
            "completion_tokens": sum(row.usage.completion_tokens for row in rows),
            "cache_read_tokens": sum(row.usage.cache_read_tokens for row in rows),
            "cache_write_tokens": sum(row.usage.cache_write_tokens for row in rows),
            "total_tokens": sum(row.usage.total_tokens for row in rows),
        }
