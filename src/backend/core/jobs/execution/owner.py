"""Route job control onto the long-lived service loop, never a model worker loop."""
from __future__ import annotations

import asyncio
import functools
import logging
import threading
from dataclasses import dataclass, field

import core.workspace.sandbox as sandbox

logger = logging.getLogger(__name__)


@dataclass
class OwnerState:
    loop: asyncio.AbstractEventLoop | None = None
    guard: threading.Lock = field(default_factory=threading.Lock)
    tasks: set[asyncio.Task] = field(default_factory=set)


_STATE = OwnerState()


def process_state() -> OwnerState:
    return _STATE


def bind():
    state, current = process_state(), asyncio.get_running_loop()
    with state.guard:
        if state.loop is not None and state.loop.is_running() and state.loop is not current:
            raise RuntimeError("Job service is already bound to another live loop")
        state.loop = current


def service_loop():
    state = process_state()
    with state.guard:
        if state.loop is None or state.loop.is_closed():
            state.loop = getattr(sandbox.get_sandbox_provider(), "_service_loop", None)
        if state.loop is None:
            raise RuntimeError("Job service is not initialized on the application loop")
        if not state.loop.is_running():
            raise RuntimeError("Job service loop is not running")
        return state.loop


def _retain(coro):
    task = asyncio.create_task(coro)
    process_state().tasks.add(task)

    def done(finished):
        process_state().tasks.discard(finished)
        if not finished.cancelled() and finished.exception():
            logger.warning("Job control operation failed: %s", type(finished.exception()).__name__)

    task.add_done_callback(done)
    return task


def owned(func):
    """Cancellation of a caller must not abandon an uncertain launch."""

    @functools.wraps(func)
    async def wrapper(*args, **kwargs):
        target = service_loop()

        async def operation():
            return await asyncio.shield(_retain(func(*args, **kwargs)))

        if target is asyncio.get_running_loop():
            return await operation()
        future = asyncio.run_coroutine_threadsafe(operation(), target)
        return await asyncio.shield(asyncio.wrap_future(future))

    return wrapper
