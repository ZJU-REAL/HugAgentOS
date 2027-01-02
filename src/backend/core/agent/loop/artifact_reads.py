"""Per-turn tracker for artifact reads."""
from __future__ import annotations
from contextvars import ContextVar
from typing import Any, Dict, Hashable, Optional

def get_artifact_read_state() -> Dict[str, int]:
    """Return the current per-turn read tracker, lazily initializing it.

    Used by ``read_artifact`` to enforce the cumulative cap.
    """
    state = artifact_read_chars_per_turn.get()
    if state is None:
        state = {}
        artifact_read_chars_per_turn.set(state)
    return state


def get_artifact_parse_memo() -> Dict[Hashable, Any]:
    """What ``read_artifact`` parsed out of office files this turn, by file content."""
    memo = _artifact_parse_memo.get()
    if memo is None:
        memo = {}
        _artifact_parse_memo.set(memo)
    return memo


def reset_artifact_read_state() -> None:
    """Clear the per-turn read tracker. Called at every turn boundary."""
    artifact_read_chars_per_turn.set({})
    _artifact_parse_memo.set({})


artifact_read_chars_per_turn: ContextVar[Optional[Dict[str, int]]] = ContextVar(
    "_artifact_read_chars_per_turn", default=None
)

_artifact_parse_memo: ContextVar[Optional[Dict[Hashable, Any]]] = ContextVar(
    "_artifact_parse_memo", default=None
)

