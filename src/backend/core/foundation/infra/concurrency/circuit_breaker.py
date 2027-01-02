"""Circuit state and invocation accounting, independent of HTTP rate limiting."""

import inspect
import time
from enum import Enum
from functools import wraps
from typing import Any, Callable, Iterable, Optional

from core.foundation.infra.logging import get_logger

logger = get_logger(__name__)


class CircuitBreakerState(Enum):
    CLOSED = 0
    OPEN = 1
    HALF_OPEN = 2


class CircuitBreakerOpenError(Exception):
    pass


class CircuitBreaker:
    """Three-state circuit breaker (CLOSED / OPEN / HALF_OPEN)."""

    def __init__(
        self, name: str, failure_threshold: int = 5, success_threshold: int = 2,
        timeout: int = 60, expected_exception: type = Exception,
    ):
        self.name = name
        self.failure_threshold = failure_threshold
        self.success_threshold = success_threshold
        self.timeout = timeout
        self.expected_exception = expected_exception
        self.failure_count = 0
        self.success_count = 0
        self.state = CircuitBreakerState.CLOSED
        self.last_failure_time: Optional[float] = None

    def _should_attempt_reset(self) -> bool:
        return self.state == CircuitBreakerState.OPEN and (
            self.last_failure_time is None or time.time() - self.last_failure_time >= self.timeout
        )

    def _on_success(self):
        if self.state == CircuitBreakerState.HALF_OPEN:
            self.success_count += 1
            if self.success_count >= self.success_threshold:
                logger.info("circuit_breaker_closed", breaker=self.name, previous_state=self.state.name)
                self.state = CircuitBreakerState.CLOSED
                self.failure_count = self.success_count = 0
        elif self.state == CircuitBreakerState.CLOSED:
            self.failure_count = 0

    def _on_failure(self):
        self.failure_count += 1
        self.last_failure_time = time.time()
        if self.state == CircuitBreakerState.HALF_OPEN:
            logger.warning("circuit_breaker_reopened", breaker=self.name)
            self.state = CircuitBreakerState.OPEN
            self.success_count = 0
        elif self.state == CircuitBreakerState.CLOSED and self.failure_count >= self.failure_threshold:
            logger.error("circuit_breaker_opened", breaker=self.name, failure_count=self.failure_count, threshold=self.failure_threshold)
            self.state = CircuitBreakerState.OPEN

    def _before_call(self) -> None:
        if self._should_attempt_reset():
            logger.info("circuit_breaker_half_open", breaker=self.name)
            self.state = CircuitBreakerState.HALF_OPEN
            self.success_count = 0
        if self.state == CircuitBreakerState.OPEN:
            raise CircuitBreakerOpenError(
                f"Circuit breaker '{self.name}' is OPEN. "
                f"Will retry in {self.timeout - (time.time() - self.last_failure_time):.0f}s"
            )

    def call(self, func: Callable, *args, **kwargs) -> Any:
        self._before_call()
        try:
            result = func(*args, **kwargs)
            self._on_success()
            return result
        except self.expected_exception:
            self._on_failure()
            raise

    async def call_async(self, func: Callable, *args, **kwargs) -> Any:
        self._before_call()
        try:
            result = await func(*args, **kwargs)
            self._on_success()
            return result
        except self.expected_exception:
            self._on_failure()
            raise

    def __call__(self, func: Callable) -> Callable:
        if inspect.iscoroutinefunction(func) or inspect.iscoroutinefunction(getattr(func, "__call__", None)):
            @wraps(func)
            async def async_wrapper(*args, **kwargs):
                return await self.call_async(func, *args, **kwargs)
            return async_wrapper

        @wraps(func)
        def sync_wrapper(*args, **kwargs):
            return self.call(func, *args, **kwargs)
        return sync_wrapper


def snapshot_circuit_breakers(breakers: Iterable[CircuitBreaker]) -> list[dict]:
    now = time.time()
    return [
        {
            "name": b.name, "state": b.state.name, "failure_count": b.failure_count,
            "failure_threshold": b.failure_threshold,
            "seconds_since_failure": None if b.last_failure_time is None else max(0.0, now - b.last_failure_time),
            "timeout": b.timeout,
        }
        for b in breakers
    ]
