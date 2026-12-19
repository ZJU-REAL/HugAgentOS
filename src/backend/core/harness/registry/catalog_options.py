"""Optional domain-owned option lists used by agent administration."""
from __future__ import annotations
from typing import Any, Callable
from core.harness.registry._slot import CollectionState

_state = CollectionState(providers=dict)
registration_state = _state.accessor()


def register_catalog_options(kind: str, provider: Callable[[Any], list[dict]]) -> None:
    _state.providers[kind] = provider


def catalog_options(kind: str, db: Any) -> list[dict]:
    provider = _state.providers.get(kind)
    return provider(db) if provider is not None else []
