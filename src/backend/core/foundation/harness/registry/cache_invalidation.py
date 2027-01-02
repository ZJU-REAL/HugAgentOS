"""Named host cache invalidations invoked by domain mutations."""
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache
from threading import RLock


@dataclass
class CacheInvalidators:
    callbacks: dict[tuple[str, str], Callable[[], None]] = field(default_factory=dict)
    lock: RLock = field(default_factory=RLock)

    def register(self, stage: str, name: str, callback: Callable[[], None]) -> None:
        with self.lock:
            self.callbacks[stage, name] = callback

    def run(
        self, stage: str, *, on_error: Callable[[str, Exception], None] | None = None
    ) -> None:
        """Run a stage's callbacks. With ``on_error`` a failure is reported and the rest still run."""
        with self.lock:
            callbacks = [(name, call) for (phase, name), call in self.callbacks.items() if phase == stage]
        for name, callback in callbacks:
            try:
                callback()
            except Exception as exc:
                if on_error is None:
                    raise
                on_error(name, exc)


@lru_cache(maxsize=1)
def cache_invalidators() -> CacheInvalidators:
    """Process-owned registration state; callbacks are installed by the host."""
    return CacheInvalidators()
