"""SandboxPool — OpenSandbox sandbox pre-warm pool for anonymous sessions."""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from typing import Any, Awaitable, Callable, Literal

from core.sandbox.errors import SandboxCapacityExhausted
from core.sandbox.providers.opensandbox.accounting import finish_accounting
from core.sandbox.providers.opensandbox.admission import background

logger = logging.getLogger(__name__)
PoolKind = Literal["jupyter"]


class _Bucket:
    __slots__ = ("idle", "in_flight", "min_idle", "max_idle", "factory")

    def __init__(self, min_idle: int, max_idle: int, factory: Callable[[], Awaitable[Any]]):
        self.idle: deque[Any] = deque()
        self.in_flight: int = 0
        self.min_idle = min_idle
        self.max_idle = max_idle
        self.factory = factory


class SandboxPool:
    def __init__(
        self,
        *,
        jupyter_min_idle: int = 1,
        jupyter_max_idle: int = 3,
        jupyter_factory: Callable[[], Awaitable[Any]],
        destroy_fn: Callable[[Any], Awaitable[None]],
        liveness_fn: Callable[[Any], Awaitable[bool]] | None = None,
        owner_fn: Callable[[Any], Awaitable[str | None]] | None = None,
    ):
        self._buckets: dict[PoolKind, _Bucket] = {
            "jupyter": _Bucket(jupyter_min_idle, jupyter_max_idle, jupyter_factory),
        }
        self._destroy = destroy_fn
        self._liveness = liveness_fn
        self._owner = owner_fn
        self._dispatch_lock = asyncio.Lock()
        self._refill_locks: dict[PoolKind, asyncio.Lock] = {"jupyter": asyncio.Lock()}
        self._closed = False
        self._refill_tasks: set[asyncio.Task] = set()

    async def acquire(self, kind: PoolKind) -> Any:
        if self._closed:
            raise RuntimeError("SandboxPool already closed")
        bucket = self._buckets[kind]
        while True:
            async with self._dispatch_lock:
                sandbox = bucket.idle.popleft() if bucket.idle else None
                bucket.in_flight += 1
            reserved = True
            try:
                if sandbox is not None:
                    owned = self._owner is not None and bool(await self._owner(sandbox))
                    alive = not owned and (self._liveness is None or await self._liveness(sandbox))
                    if not owned and self._owner is not None and await self._owner(sandbox):
                        owned = True
                    if owned or not alive:
                        reserved = False
                        await finish_accounting(self._unreserve(bucket))
                        if not owned:
                            await self._safe_destroy(sandbox)
                        continue
                else:
                    sandbox = await bucket.factory()
                self._kick_refill(kind)
                return sandbox
            except BaseException:
                if reserved:
                    await finish_accounting(self._unreserve(bucket))
                raise

    async def release(
        self,
        kind: PoolKind,
        sbx: Any,
        *,
        reuse: bool,
        destroy: bool = True,
        can_destroy: Callable[[], bool] | None = None,
    ) -> None:
        bucket = self._buckets[kind]
        allowed = lambda: destroy and (can_destroy is None or can_destroy())
        async with self._dispatch_lock:
            bucket.in_flight -= 1
            if reuse and allowed() and len(bucket.idle) < bucket.max_idle:
                bucket.idle.append(sbx)
                return
        if allowed():
            await self._safe_destroy(sbx)
        self._kick_refill(kind)

    async def warmup(self) -> None:
        for kind in self._buckets:
            self._kick_refill(kind)

    async def sweep_and_refill(self) -> int:
        """Probe idle handles, evict dead/foreign ones, and refill back to min_idle."""
        if self._closed:
            return 0
        evicted = 0
        for kind, bucket in self._buckets.items():
            if self._liveness is not None:
                async with self._dispatch_lock:
                    candidates = list(bucket.idle)
                if candidates:
                    async def probe(sbx):
                        if self._owner is not None and await self._owner(sbx):
                            return "foreign"
                        return await self._liveness(sbx)

                    results = await asyncio.gather(*(probe(sbx) for sbx in candidates), return_exceptions=True)
                    dead = [s for s, r in zip(candidates, results) if r is False or r == "foreign"]
                    foreign = {id(s) for s, r in zip(candidates, results) if r == "foreign"}
                    if dead:
                        async with self._dispatch_lock:
                            removed = []
                            for sbx in dead:
                                try:
                                    bucket.idle.remove(sbx)
                                    removed.append(sbx)
                                except ValueError:
                                    pass
                        for sbx in removed:
                            logger.info("[sandbox-pool] sweep: evicting dead idle sandbox kind=%s id=%s; refilling", kind, getattr(sbx, "id", "?"))
                            if id(sbx) not in foreign and (self._owner is None or not await self._owner(sbx)):
                                await self._safe_destroy(sbx)
                        evicted += len(removed)
            self._kick_refill(kind)
        return evicted

    async def shutdown(self) -> None:
        self._closed = True
        for t in list(self._refill_tasks):
            t.cancel()
        for t in list(self._refill_tasks):
            try:
                await t
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        for bucket in self._buckets.values():
            while bucket.idle:
                sbx = bucket.idle.popleft()
                if self._owner is None or not await self._owner(sbx):
                    await self._safe_destroy(sbx)

    def stats(self) -> dict[str, dict[str, int]]:
        return {
            kind: {"idle": len(b.idle), "in_flight": b.in_flight, "min_idle": b.min_idle, "max_idle": b.max_idle}
            for kind, b in self._buckets.items()
        }

    def idle_sandboxes(self) -> list[tuple[str, Any]]:
        return [(kind, sbx) for kind, b in self._buckets.items() for sbx in list(b.idle)]

    def _kick_refill(self, kind: PoolKind) -> None:
        if self._closed or self._refill_locks[kind].locked():
            return
        task = asyncio.create_task(self._refill(kind))
        self._refill_tasks.add(task)
        task.add_done_callback(self._refill_tasks.discard)

    async def _refill(self, kind: PoolKind) -> None:
        if self._refill_locks[kind].locked():
            return
        async with self._refill_locks[kind]:
            await self._refill_inner(kind)

    async def _refill_inner(self, kind: PoolKind) -> None:
        bucket = self._buckets[kind]
        while not self._closed:
            async with self._dispatch_lock:
                if bucket.min_idle - len(bucket.idle) <= 0:
                    return
                bucket.in_flight += 1
            try:
                with background():
                    sbx = await bucket.factory()
            except asyncio.CancelledError:
                async with self._dispatch_lock:
                    bucket.in_flight -= 1
                raise
            except SandboxCapacityExhausted:
                async with self._dispatch_lock:
                    bucket.in_flight -= 1
                return
            except Exception as e:  # noqa: BLE001
                logger.warning("[sandbox-pool] refill kind=%s factory failed: %s", kind, e)
                async with self._dispatch_lock:
                    bucket.in_flight -= 1
                await asyncio.sleep(2)
                continue
            async with self._dispatch_lock:
                bucket.in_flight -= 1
                pass_to_destroy = sbx if (self._closed or len(bucket.idle) >= bucket.max_idle) else None
                if pass_to_destroy is None:
                    bucket.idle.append(sbx)
            if pass_to_destroy is not None:
                await self._safe_destroy(pass_to_destroy)
                return

    async def _safe_destroy(self, sbx: Any) -> None:
        try:
            await self._destroy(sbx)
        except Exception as e:  # noqa: BLE001
            logger.warning("[sandbox-pool] destroy failed: %s", e)

    async def _unreserve(self, bucket):
        async with self._dispatch_lock:
            bucket.in_flight -= 1
