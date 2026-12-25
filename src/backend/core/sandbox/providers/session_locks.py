"""Per-(event loop, session) asyncio locks shared by the cloud sandbox providers."""

from __future__ import annotations

import asyncio
import threading
from weakref import WeakValueDictionary


class SessionLockMixin:
    """Hand out one ``asyncio.Lock`` per session **per event loop**.

    Providers are process-wide singletons, but worker threads, scripts and tests may call
    them from loops of their own, and an ``asyncio.Lock`` raises on any loop but the first
    that awaited it. Entries are weak, so unused locks disappear. The registry lock only
    guards the dict (no ``await`` inside); it must be a thread lock to work across loops.
    """

    def _init_session_locks(self) -> None:
        self._session_locks: WeakValueDictionary[tuple[int, str], asyncio.Lock] = WeakValueDictionary()
        self._registry_lock = threading.Lock()

    async def _get_session_lock(self, session_id: str) -> asyncio.Lock:
        key = (id(asyncio.get_running_loop()), session_id)
        with self._registry_lock:
            lock = self._session_locks.get(key)
            if lock is None:
                lock = asyncio.Lock()
                self._session_locks[key] = lock
            return lock
