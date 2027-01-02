"""One value per running event loop, released with the loop.

Clients, semaphores and similar objects bind to the loop that first uses them, so
code reachable from several loops (worker threads, tests, ``asyncio.run``) keeps
one per loop. The value is stored on the loop object itself rather than in a
module-level map keyed by the loop: a value that references its loop (an
``asyncio.Semaphore`` that has waited, a task) then forms a cycle the garbage
collector can free, instead of a global entry that keeps the dead loop alive.

Only the loop's own thread touches its slot, so no lock is needed.
"""

from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable, Generic, Optional, TypeVar

T = TypeVar("T")

_SLOTS_ATTR = "_hugagent_loop_locals"


async def _close_at_shutdown(slots: dict, key: Any, value: Any, close: Callable[[Any], Awaitable[Any]]):
    """Parked async generator: the loop's ``shutdown_asyncgens`` (run by
    ``asyncio.run`` and other runners before closing) resumes it to close ``value``."""
    try:
        yield
    finally:
        if slots.get(key, (None,))[0] is value:
            del slots[key]
        await close(value)


class LoopLocal(Generic[T]):
    def __init__(
        self,
        factory: Callable[[], T],
        *,
        close: Optional[Callable[[T], Awaitable[Any]]] = None,
        stale: Optional[Callable[[T], bool]] = None,
    ) -> None:
        self._factory = factory
        self._close = close
        self._stale = stale

    def _slots(self) -> dict:
        return vars(asyncio.get_running_loop()).setdefault(_SLOTS_ATTR, {})

    def get(self) -> T:
        """The current loop's value, built on first use (or when ``stale`` says so)."""
        slots = self._slots()
        entry = slots.get(self)
        if entry is not None and not (self._stale and self._stale(entry[0])):
            return entry[0]
        value = self._factory()
        closer = None
        if self._close is not None:
            closer = _close_at_shutdown(slots, self, value, self._close)
            # Start it now so it registers with this loop and parks at its yield.
            try:
                closer.asend(None).send(None)
            except StopIteration:
                pass
        slots[self] = (value, closer)
        return value

    def discard(self) -> None:
        """Forget the current loop's value; the next ``get`` builds a new one."""
        self._slots().pop(self, None)


def loop_local(
    factory: Callable[[], T],
    *,
    close: Optional[Callable[[T], Awaitable[Any]]] = None,
    stale: Optional[Callable[[T], bool]] = None,
) -> LoopLocal[T]:
    """A per-loop slot built by ``factory``. ``close`` is awaited on the value when
    the loop shuts down its async generators; ``stale`` replaces a value it rejects."""
    return LoopLocal(factory, close=close, stale=stale)
