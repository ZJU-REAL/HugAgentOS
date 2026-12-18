"""Process caches for prompt versions."""
from __future__ import annotations
from dataclasses import dataclass, field
from threading import Lock
from typing import Dict


@dataclass
class PromptVersionsState:
    fs_parts_cache: Dict[str, tuple] = field(default_factory=lambda: {})
    fs_parts_cache_lock: object = field(default_factory=lambda: Lock())


_STATE = PromptVersionsState()


def process_state() -> PromptVersionsState:
    return _STATE
