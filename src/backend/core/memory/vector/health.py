"""The circuit breaker that short-circuits an unhealthy vector store, for reads and writes."""

from __future__ import annotations

from core.foundation.config.settings import settings
from core.foundation.infra.concurrency.circuit_breaker import CircuitBreaker as _InfraCircuitBreaker
from core.foundation.infra.concurrency.circuit_breaker import CircuitBreakerState


class CircuitBreaker(_InfraCircuitBreaker):
    """Reuses `core.foundation.infra.concurrency.circuit_breaker.CircuitBreaker` (three-state machine),
    additionally exposing `is_open()` plus public `record_success()` / `record_failure()`.

    Why a local subclass is needed: the base class's `.call()` / `.call_async()` are
    "decorator-style" calls that wrap the business function, whereas the memory
    module's callers (retrieve / writers) use a manual "check state first, then decide
    whether to skip" pattern and need a lightweight is_open() interface.
    """

    def is_open(self) -> bool:
        if self._should_attempt_reset():
            self.state = CircuitBreakerState.HALF_OPEN
            self.success_count = 0
        return self.state == CircuitBreakerState.OPEN

    def record_success(self) -> None:
        self._on_success()

    def record_failure(self) -> None:
        self._on_failure()


# Global Milvus circuit breaker (shared by retrieve / write)
milvus_breaker = CircuitBreaker(
    name="memory_milvus",
    failure_threshold=settings.memory.breaker_threshold,
    success_threshold=1,
    timeout=settings.memory.breaker_cooldown_s,
)
