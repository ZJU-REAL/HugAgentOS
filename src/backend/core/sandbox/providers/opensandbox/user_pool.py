"""Per-user OpenSandbox warm-pool ownership and capacity."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from typing import Any, Callable, Optional

from core.sandbox.errors import SandboxError
from core.sandbox.providers.opensandbox.accounting import finish_accounting

logger = logging.getLogger(__name__)


class _JupyterUserPool:
    """User-bound jupyter idle queue enforcing per-user isolation and owner checks."""

    __slots__ = (
        "_idle", "_in_flight", "_factory", "_destroy", "_liveness", "_owner",
        "_max_idle_per_user", "_max_in_flight_per_user", "_lock", "_closed",
    )

    def __init__(
        self,
        *,
        factory: Any,
        destroy_fn: Any,
        max_idle_per_user: int = 2,
        max_in_flight_per_user: int = 8,
        liveness_fn: Any = None,
        owner_fn: Any = None,
    ) -> None:
        self._idle: dict[str, deque[tuple[Any, float]]] = {}
        self._in_flight: dict[str, int] = {}
        self._factory = factory
        self._destroy = destroy_fn
        self._liveness = liveness_fn
        self._owner = owner_fn
        self._max_idle_per_user = max_idle_per_user
        self._max_in_flight_per_user = max_in_flight_per_user
        self._lock = asyncio.Lock()
        self._closed = False

    async def acquire(self, user_id: str) -> Any:
        if self._closed:
            raise RuntimeError("_JupyterUserPool already closed")
        while True:
            async with self._lock:
                queue = self._idle.get(user_id)
                candidate = queue.popleft()[0] if queue else None
                count = self._in_flight.get(user_id, 0)
                if candidate is None and count >= self._max_in_flight_per_user:
                    raise SandboxError(
                        f"per-user jupyter sandbox cap reached (user={user_id}, in_flight={count}, cap={self._max_in_flight_per_user})"
                    )
                self._in_flight[user_id] = count + 1
            reserved = True
            try:
                if candidate is not None:
                    owned = await self._disown_if_owned(candidate, user_id, "acquire") is not None
                    alive = not owned and (self._liveness is None or await self._liveness(candidate))
                    if not owned and await self._disown_if_owned(candidate, user_id, "acquire") is not None:
                        owned = True
                    if owned or not alive:
                        reserved = False
                        await finish_accounting(self._unreserve(user_id))
                        if not owned:
                            await self._safe_destroy(candidate)
                        continue
                    return candidate
                sandbox = await self._factory(user_id)
                if self._closed:
                    reserved = False
                    await finish_accounting(self._unreserve(user_id))
                    await self._safe_destroy(sandbox)
                    raise RuntimeError("_JupyterUserPool closed during sandbox creation")
                return sandbox
            except BaseException:
                if reserved:
                    await finish_accounting(self._unreserve(user_id))
                raise

    async def release(
        self,
        user_id: str,
        sbx: Any,
        *,
        reuse: bool,
        destroy: bool = True,
        can_destroy: Optional[Callable[[], bool]] = None,
    ) -> None:
        should_destroy: Optional[Any] = None
        allowed = lambda: destroy and (can_destroy is None or can_destroy())
        async with self._lock:
            self._in_flight[user_id] = max(self._in_flight.get(user_id, 0) - 1, 0)
            if reuse and allowed() and not self._closed:
                q = self._idle.setdefault(user_id, deque())
                if len(q) < self._max_idle_per_user:
                    q.append((sbx, time.monotonic()))
                    logger.info("[jupyter-user-pool] release user=%s sandbox_id=%s -> idle (idle_count=%d)", user_id, getattr(sbx, "id", "?"), len(q))
                else:
                    should_destroy = sbx
            else:
                should_destroy = sbx
        if should_destroy is not None and allowed():
            await self._safe_destroy(should_destroy)

    async def adopt(self, user_id: str, sbx: Any) -> bool:
        if self._closed:
            return False
        async with self._lock:
            q = self._idle.setdefault(user_id, deque())
            if len(q) >= self._max_idle_per_user:
                return False
            q.append((sbx, time.monotonic()))
            return True

    async def reap_idle(self, ttl_s: float) -> int:
        if self._closed or ttl_s <= 0:
            return 0
        now, expired = time.monotonic(), []
        async with self._lock:
            for uid, q in list(self._idle.items()):
                kept: deque[tuple[Any, float]] = deque()
                while q:
                    sbx, ts = q.popleft()
                    (expired.append((uid, sbx)) if now - ts > ttl_s else kept.append((sbx, ts)))
                self._idle[uid] = kept
        destroyed = 0
        for uid, sbx in expired:
            if await self._disown_if_owned(sbx, uid, "reap") is not None:
                continue
            logger.info("[jupyter-user-pool] reaping idle sandbox_id=%s (idle > %ds)", getattr(sbx, "id", "?"), int(ttl_s))
            await self._safe_destroy(sbx)
            destroyed += 1
        return destroyed

    async def shutdown(self) -> None:
        self._closed = True
        async with self._lock:
            buckets = list(self._idle.items())
            self._idle.clear()
        for user_id, q in buckets:
            while q:
                sbx, _ = q.popleft()
                if await self._disown_if_owned(sbx, user_id, "shutdown") is None:
                    await self._safe_destroy(sbx)

    async def _disown_if_owned(self, sbx: Any, user_id: str, stage: str) -> Optional[str]:
        if self._owner is None:
            return None
        owner = await self._owner(sbx)
        if owner is None:
            return None
        logger.info(
            "[jupyter-user-pool] %s: sandbox_id=%s user=%s is bound to session %s; dropping from idle",
            stage, getattr(sbx, "id", "?"), user_id, owner,
        )
        return str(owner)

    async def _safe_destroy(self, sbx: Any) -> None:
        try:
            await self._destroy(sbx)
        except Exception as e:  # noqa: BLE001
            logger.warning("[jupyter-user-pool] destroy failed: %s", e)

    def stats(self) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = {}
        for uid, q in list(self._idle.items()):
            out.setdefault(uid, {"idle": 0, "in_flight": 0})["idle"] = len(q)
        for uid, cnt in list(self._in_flight.items()):
            out.setdefault(uid, {"idle": 0, "in_flight": 0})["in_flight"] = cnt
        return out

    def idle_sandboxes(self) -> list[tuple[str, Any, float]]:
        return [(uid, sbx, ts) for uid, q in list(self._idle.items()) for sbx, ts in list(q)]

    async def _unreserve(self, user_id):
        async with self._lock:
            self._in_flight[user_id] = max(0, self._in_flight.get(user_id, 0) - 1)
