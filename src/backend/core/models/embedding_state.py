"""Embedding request limits and dimension cache, shared across consumers."""
from __future__ import annotations
from dataclasses import dataclass, field


@dataclass
class EmbeddingState:
    DETECTED_DIM_CACHE: dict[tuple[str, str], int] = field(default_factory=lambda: {})
    # Monotonic time of the last failed dimension probe per (url, model): while it is
    # fresh, callers get the fallback dim at once instead of waiting on a dead endpoint.
    FAILED_DIM_PROBE_AT: dict[tuple[str, str], float] = field(default_factory=lambda: {})


_STATE = EmbeddingState()


def process_state() -> EmbeddingState:
    return _STATE
