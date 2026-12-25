"""Per-turn inputs that agent assembly reads once and every consumer of the turn shares.

A chat turn reads the same per-(user, chat) state in several places: the runner
needs the orchestration profile's memory budget before the agent exists, the
factory needs the same profile, and intent routing (``mode_slug=auto``) may
assemble the main agent a second time for another mode. Nothing changes these
values before the run starts -- activations are written by tools during the run
and by the first assembly for capabilities this same turn invoked, which the
second assembly re-derives from the same invocation -- so each value is loaded
once and shared.

A run's tools may change these values, so a memo never outlives its turn:
callers that assemble outside a chat turn (jobs, plans, sub-agents) get a fresh
one per assembly.
"""

from __future__ import annotations

import threading
from typing import Any, Callable, Dict, Hashable, List, Optional


class TurnInputs:
    """Thread-safe memo: each key is loaded at most once (stages run in worker threads)."""

    def __init__(self) -> None:
        self._values: Dict[Hashable, Any] = {}
        self._lock = threading.Lock()
        self._loading: Dict[Hashable, threading.Lock] = {}

    def once(self, key: Hashable, load: Callable[[], Any]) -> Any:
        """``load()``'s result for ``key``; concurrent callers wait for the first load.

        A failed load is not remembered, so the next caller retries it.
        """
        with self._lock:
            if key in self._values:
                return self._values[key]
            gate = self._loading.setdefault(key, threading.Lock())
        with gate:
            with self._lock:
                if key in self._values:
                    return self._values[key]
            value = load()
            with self._lock:
                self._values[key] = value
            return value

    def stored_approval_mode(self, user_id: Optional[str]) -> str:
        """The approval preset the user saved (assembly applies it when none is given)."""
        from core.sandbox.permissions.approval import resolve_approval_mode

        return self.once(
            ("approval_mode", user_id or ""),
            lambda: resolve_approval_mode(None, user_id=user_id),
        )

    def orchestration_profile(self, task_type: str, user_id: str):
        """The agent profile governing this turn's ``task_type`` (blocking)."""
        from core.evolution.profiles.profile_selection import load_active_profile

        return self.once(
            ("orchestration_profile", task_type, user_id),
            lambda: load_active_profile(task_type=task_type, user_id=user_id),
        )

    def chat_extra_data(self, chat_id: str) -> Dict[str, Any]:
        """``ChatSession.extra_data`` of the turn's chat (blocking; ``{}`` if absent)."""
        from core.db.repository.chat import read_chat_extra_data

        return self.once(("chat_extra_data", chat_id), lambda: read_chat_extra_data(chat_id))

    def visible_plugins(self, user_id: str) -> List[Any]:
        """The ``InstalledPlugin`` rows the user sees (blocking; detached, read-only)."""
        from core.capabilities.plugins.runtime.models import load_visible_installations

        return self.once(("visible_plugins", user_id), lambda: load_visible_installations(user_id))
