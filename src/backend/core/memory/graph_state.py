"""Process-wide Neo4j driver state for the memory graph."""
from __future__ import annotations
import threading
from dataclasses import dataclass, field


@dataclass
class GraphState:
    driver: object = None
    driver_lock: object = field(default_factory=lambda: threading.Lock())
    schema_ready: object = False


_STATE = GraphState()


def process_state() -> GraphState:
    return _STATE
