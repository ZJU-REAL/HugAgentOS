"""Physical model-attempt instrumentation below AgentScope's retry loop."""

from __future__ import annotations

import asyncio
import inspect
import time
from collections.abc import AsyncGenerator, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from typing import Any

from core.foundation.harness.usage import (
    AttemptUsage,
    UsageAttempt,
    UsageRecorder,
    attempt_status_for_exception,
    record_usage_safely,
)
from core.foundation.observability.log_context import model_call_id


@dataclass(frozen=True)
class ModelUsageContext:
    run_id: str
    recorder: UsageRecorder


CURRENT_MODEL_USAGE: ContextVar[ModelUsageContext | None] = ContextVar(
    "CURRENT_MODEL_USAGE", default=None
)
_RETRY_SEQUENCES: ContextVar[dict[str, int] | None] = ContextVar(
    "MODEL_USAGE_RETRY_SEQUENCES", default=None
)
_RECORDED_FAILURES: ContextVar[frozenset[int]] = ContextVar(
    "MODEL_USAGE_RECORDED_FAILURES", default=frozenset()
)
_ATTEMPT_STARTS: ContextVar[dict[str, float] | None] = ContextVar(
    "MODEL_USAGE_ATTEMPT_STARTS", default=None
)


def _reset(var: ContextVar[Any], token: Any) -> None:
    try:
        var.reset(token)
    except ValueError:
        pass


@contextmanager
def model_usage_scope(run_id: str, recorder: UsageRecorder | None) -> Iterator[None]:
    """Bind all provider tries in one reasoning operation to a durable run."""
    if not run_id or recorder is None:
        yield
        return
    tokens = (
        (CURRENT_MODEL_USAGE, CURRENT_MODEL_USAGE.set(ModelUsageContext(run_id, recorder))),
        (_RETRY_SEQUENCES, _RETRY_SEQUENCES.set({})),
        (_RECORDED_FAILURES, _RECORDED_FAILURES.set(frozenset())),
        (_ATTEMPT_STARTS, _ATTEMPT_STARTS.set({})),
    )
    try:
        yield
    finally:
        for var, tok in reversed(tokens):
            _reset(var, tok)


def _attempt_key(model: Any, model_name: str) -> str:
    return f"{id(model)}:{model_name}"


def _update_ctx_map(var: ContextVar[dict[str, Any] | None], key: str, value: Any) -> None:
    values = dict(var.get() or {})
    if value is None:
        values.pop(key, None)
    else:
        values[key] = value
    var.set(values)


def _retry_of(key: str) -> int | None:
    return (_RETRY_SEQUENCES.get() or {}).get(key)


def _set_retry(key: str, sequence: int | None) -> None:
    _update_ctx_map(_RETRY_SEQUENCES, key, int(sequence) if sequence is not None else None)


def note_provider_retry_started(model: Any, model_name: str, started: float) -> None:
    """Tell the outer wrapper when an internally retried request really began."""
    key = _attempt_key(model, str(model_name or getattr(model, "model", "") or "unknown"))
    _update_ctx_map(_ATTEMPT_STARTS, key, float(started))


def _attempt_started(key: str, fallback: float) -> float:
    return (_ATTEMPT_STARTS.get() or {}).get(key, fallback)


def _clear_attempt_started(key: str) -> None:
    _update_ctx_map(_ATTEMPT_STARTS, key, None)


def _mark_failure_recorded(exc: BaseException) -> None:
    _RECORDED_FAILURES.set(_RECORDED_FAILURES.get() | {id(exc)})


def _failure_was_recorded(exc: BaseException) -> bool:
    return id(exc) in _RECORDED_FAILURES.get()


def _read(obj: Any, name: str, default: Any = None) -> Any:
    """Read one field off a usage payload (works for DictMixin, objects, and mappings)."""
    try:
        value = getattr(obj, name)
    except (AttributeError, KeyError, TypeError):
        if isinstance(obj, Mapping):
            try:
                value = obj[name]
            except (KeyError, TypeError):
                return default
        else:
            return default
    return default if value is None else value


def usage_from_response(response: Any) -> AttemptUsage:
    usage = _read(response, "usage")
    if usage is None:
        return AttemptUsage()
    input_details = _read(usage, "input_tokens_details")
    return AttemptUsage(
        prompt_tokens=int(_read(usage, "input_tokens") or _read(usage, "prompt_tokens", 0) or 0),
        completion_tokens=int(
            _read(usage, "output_tokens") or _read(usage, "completion_tokens", 0) or 0
        ),
        cache_read_tokens=int(
            _read(usage, "cache_input_tokens")
            or _read(usage, "cache_read_tokens")
            or _read(input_details, "cached_tokens", 0)
            or 0
        ),
        cache_write_tokens=int(
            _read(usage, "cache_creation_input_tokens")
            or _read(usage, "cache_write_tokens", 0)
            or 0
        ),
    )


async def _record_safely(recorder: UsageRecorder, attempt: UsageAttempt) -> UsageAttempt | None:
    if call_id := model_call_id.get():
        attempt = replace(attempt, metadata={**attempt.metadata, "gateway_call_id": call_id})
    return await record_usage_safely(recorder, attempt)


async def _record_attempt(
    context: ModelUsageContext,
    *,
    operation: str,
    provider: str,
    status: str,
    retry_of: int | None,
    started: float,
    metadata: dict[str, Any],
    usage: AttemptUsage | None = None,
) -> UsageAttempt | None:
    return await _record_safely(
        context.recorder,
        UsageAttempt(
            run_id=context.run_id,
            kind="model",
            operation_name=operation,
            provider=provider,
            model=operation,
            status=status,
            retry_of=retry_of,
            latency_ms=int((time.monotonic() - started) * 1_000),
            usage=usage or AttemptUsage(),
            metadata=metadata,
        ),
    )


async def record_provider_failure(
    model: Any,
    model_name: str,
    exc: BaseException,
    *,
    started: float,
    provider: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> None:
    """Record a provider request rejected inside a model-level fallback."""
    if (context := CURRENT_MODEL_USAGE.get()) is None:
        return
    operation = str(model_name or getattr(model, "model", "") or "unknown")
    key = _attempt_key(model, operation)
    recorded = await _record_attempt(
        context,
        operation=operation,
        provider=str(provider or getattr(model, "provider_id", "") or type(model).__name__),
        status=attempt_status_for_exception(exc),
        retry_of=_retry_of(key),
        started=started,
        metadata={"physical_provider_request": True, **(metadata or {})},
    )
    if recorded is not None:
        _set_retry(key, recorded.attempt_seq)
        _mark_failure_recorded(exc)


async def record_external_model_attempt(
    owner: Any,
    *,
    operation_name: str,
    provider: str,
    status: str,
    started: float,
    usage: AttemptUsage | None = None,
    metadata: dict[str, Any] | None = None,
) -> UsageAttempt | None:
    """Record one direct provider request made outside an AgentScope model."""
    if (context := CURRENT_MODEL_USAGE.get()) is None:
        return None
    operation = str(operation_name or "unknown")
    key = _attempt_key(owner, operation)
    recorded = await _record_attempt(
        context,
        operation=operation,
        provider=str(provider or "unknown"),
        status=status,
        retry_of=_retry_of(key),
        started=started,
        usage=usage,
        metadata={"physical_provider_request": True, **(metadata or {})},
    )
    if status in {"failed", "timeout"}:
        if recorded is not None:
            _set_retry(key, recorded.attempt_seq)
    else:
        _set_retry(key, None)
    return recorded


class _MeasuredCalls:
    """Records every physical ``_call_api`` request of one model while a run is bound."""

    def __init__(self, model: Any, original: Any, provider: str | None) -> None:
        self._model, self._original, self._provider = model, original, provider

    def _provider_name(self) -> str:
        model = self._model
        return str(
            self._provider
            or getattr(model, "provider_id", "")
            or getattr(model, "provider", "")
            or getattr(model, "provider_name", "")
            or type(model).__name__
        )

    async def call(self, model_name: str, *args: Any, **kwargs: Any) -> Any:
        if (context := CURRENT_MODEL_USAGE.get()) is None:
            return await self._original(model_name, *args, **kwargs)

        model_call_id.set("")
        started = time.monotonic()
        operation = str(model_name or getattr(self._model, "model", "") or "unknown")
        key = _attempt_key(self._model, operation)
        _clear_attempt_started(key)

        async def record(
            status: str, usage: AttemptUsage | None = None, *, stream: bool = False
        ) -> UsageAttempt | None:
            return await _record_attempt(
                context,
                operation=operation,
                provider=self._provider_name(),
                status=status,
                retry_of=_retry_of(key),
                started=_attempt_started(key, started),
                usage=usage,
                metadata={"method": "_call_api", "stream": stream},
            )

        try:
            response = await self._original(model_name, *args, **kwargs)
        except asyncio.CancelledError:
            await record("cancelled")
            _forget_attempt(key)
            raise
        except Exception as exc:
            if not _failure_was_recorded(exc):
                if (recorded := await record(attempt_status_for_exception(exc))) is not None:
                    _set_retry(key, recorded.attempt_seq)
            raise

        if inspect.isasyncgen(response):
            return _measured_stream(response, key, record)
        await record("success", usage_from_response(response))
        _forget_attempt(key)
        return response


def _forget_attempt(key: str) -> None:
    """This operation is over: the next request under ``key`` retries nothing."""
    _set_retry(key, None)
    _clear_attempt_started(key)


async def _measured_stream(
    response: AsyncGenerator[Any, None], key: str, record: Any
) -> AsyncGenerator[Any, None]:
    """Pass the stream on and record it when it ends, with the usage of its last item."""
    last, status = None, "cancelled"
    try:
        async for item in response:
            last = item
            yield item
        status = "success"
    except Exception as exc:
        status = attempt_status_for_exception(exc)
        raise
    finally:
        recorded = await record(status, usage_from_response(last), stream=True)
        if status not in {"failed", "timeout"}:
            _forget_attempt(key)
        elif recorded is not None:
            _set_retry(key, recorded.attempt_seq)


def instrument_model_usage(model: Any, *, provider: str | None = None) -> Any:
    """Install one wrapper around the model's physical API method."""
    if getattr(model, "_jx_usage_instrumented", False):
        return model
    original = getattr(model, "_call_api", None)
    if callable(original):
        model._call_api = _MeasuredCalls(model, original, provider).call
    model._jx_usage_instrumented = True
    return model
