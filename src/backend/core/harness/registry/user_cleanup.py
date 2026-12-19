"""Transactional cleanup contributions for ORM user deletion."""
from __future__ import annotations
from typing import Any, Callable
from core.harness.registry._slot import CollectionState

_state = CollectionState(handlers=list)
registration_state = _state.accessor()


def register_user_cleanup(handler: Callable[[Any, Any], None]) -> None:
    if handler not in _state.handlers:
        _state.handlers.append(handler)


def cleanup_user(session: Any, user: Any) -> None:
    for handler in tuple(_state.handlers):
        handler(session, user)
