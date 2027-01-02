"""Short-lived shared TTL keyspace (Redis when configured, in-process map otherwise)."""

from __future__ import annotations

import threading
import time
from typing import Optional, Protocol, runtime_checkable

from core.foundation.infra.redis import get_redis, redis_configured
from redis.exceptions import WatchError


def _seconds(ttl: int) -> int:
    ttl = int(ttl)
    if ttl <= 0:
        raise ValueError(f"ttl must be a positive number of seconds, got {ttl}")
    return ttl


@runtime_checkable
class EphemeralState(Protocol):
    async def keys(self, prefix: str) -> list[str]: ...
    async def compare_exchange(self, key: str, expected: str, value: str, *, ttl: int) -> bool: ...
    async def release(self, key: str, token: str) -> bool: ...
    async def get(self, key: str) -> Optional[str]: ...
    async def get_many(self, keys: list[str]) -> dict[str, str]: ...
    async def put(self, key: str, value: str, *, ttl: int) -> None: ...
    async def mutate_if(
        self, expected: dict[str, Optional[str]], values: dict[str, str], *, remove: tuple[str, ...] = (), ttl: int,
    ) -> bool: ...
    async def take(self, key: str) -> Optional[str]: ...
    async def drop(self, *keys: str) -> None: ...
    async def bump(self, key: str, amount: float = 1.0, *, ttl: int) -> float: ...
    async def claim(self, key: str, *, ttl: int) -> bool: ...
    async def hold(self, key: str, token: str, *, ttl: int) -> bool: ...


class RedisEphemeralState:
    """Redis-backed implementation."""

    async def keys(self, prefix: str) -> list[str]:
        return [key async for key in get_redis().scan_iter(match=prefix + "*", count=128)]

    async def _watch_and_apply(self, expected: dict[str, Optional[str]], apply) -> bool:
        async with get_redis().pipeline() as pipe:
            try:
                if expected:
                    await pipe.watch(*expected)
                    for k, v in expected.items():
                        if await pipe.get(k) != v:
                            return False
                pipe.multi()
                apply(pipe)
                await pipe.execute()
                return True
            except WatchError:
                return False

    async def compare_exchange(self, key: str, expected: str, value: str, *, ttl: int) -> bool:
        expiry = _seconds(ttl)
        return await self._watch_and_apply({key: expected}, lambda p: p.set(key, value, ex=expiry))

    async def release(self, key: str, token: str) -> bool:
        return await self._watch_and_apply({key: token}, lambda p: p.delete(key))

    async def get(self, key: str) -> Optional[str]:
        return await get_redis().get(key)

    async def get_many(self, keys: list[str]) -> dict[str, str]:
        """The live entries among ``keys``, in one round trip."""
        values = await get_redis().mget(keys) if keys else []
        return {key: value for key, value in zip(keys, values) if value is not None}

    async def put(self, key: str, value: str, *, ttl: int) -> None:
        await get_redis().set(key, value, ex=_seconds(ttl))

    async def mutate_if(
        self, expected: dict[str, Optional[str]], values: dict[str, str], *, remove: tuple[str, ...] = (), ttl: int,
    ) -> bool:
        expiry = _seconds(ttl)

        def apply(pipe):
            for k, v in values.items():
                pipe.set(k, v, ex=expiry)
            if remove:
                pipe.delete(*remove)

        return await self._watch_and_apply(expected, apply)

    async def take(self, key: str) -> Optional[str]:
        return await get_redis().getdel(key)

    async def drop(self, *keys: str) -> None:
        if keys:
            await get_redis().delete(*keys)

    async def bump(self, key: str, amount: float = 1.0, *, ttl: int) -> float:
        redis = get_redis()
        total = await redis.incrbyfloat(key, amount)
        await redis.expire(key, _seconds(ttl))
        return float(total)

    async def claim(self, key: str, *, ttl: int) -> bool:
        return bool(await get_redis().set(key, "1", ex=_seconds(ttl), nx=True))

    async def hold(self, key: str, token: str, *, ttl: int) -> bool:
        ttl_ms = _seconds(ttl) * 1000
        if await get_redis().set(key, token, px=ttl_ms, nx=True):
            return True
        return await self._watch_and_apply({key: token}, lambda p: p.pexpire(key, ttl_ms))


class LocalEphemeralState:
    """In-process implementation guarded by a plain threading.Lock."""

    def __init__(self) -> None:
        self._entries: dict[str, tuple[float, str]] = {}
        self._lock = threading.Lock()

    def _prune(self, now: float) -> None:
        for key in [k for k, (exp, _) in self._entries.items() if exp <= now]:
            self._entries.pop(key, None)

    def _read(self, key: str, *, pop: bool = False) -> Optional[str]:
        now = time.time()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            expires_at, value = entry
            if expires_at <= now:
                self._entries.pop(key, None)
                return None
            if pop:
                self._entries.pop(key, None)
            return value

    async def keys(self, prefix: str) -> list[str]:
        with self._lock:
            self._prune(time.time())
            return [k for k in self._entries if k.startswith(prefix)]

    async def compare_exchange(self, key: str, expected: str, value: str, *, ttl: int) -> bool:
        expiry = _seconds(ttl)
        with self._lock:
            now = time.time()
            self._prune(now)
            entry = self._entries.get(key)
            if entry is None or entry[1] != expected:
                return False
            self._entries[key] = (now + expiry, value)
            return True

    async def release(self, key: str, token: str) -> bool:
        with self._lock:
            self._prune(time.time())
            entry = self._entries.get(key)
            if entry is None or entry[1] != token:
                return False
            self._entries.pop(key)
            return True

    async def get(self, key: str) -> Optional[str]:
        return self._read(key)

    async def get_many(self, keys: list[str]) -> dict[str, str]:
        found = {key: self._read(key) for key in keys}
        return {key: value for key, value in found.items() if value is not None}

    async def put(self, key: str, value: str, *, ttl: int) -> None:
        expiry = _seconds(ttl)
        with self._lock:
            now = time.time()
            self._prune(now)
            self._entries[key] = (now + expiry, value)

    async def mutate_if(
        self, expected: dict[str, Optional[str]], values: dict[str, str], *, remove: tuple[str, ...] = (), ttl: int,
    ) -> bool:
        expiry, now = _seconds(ttl), time.time()
        with self._lock:
            self._prune(now)
            for k, v in expected.items():
                entry = self._entries.get(k)
                if (entry[1] if entry is not None else None) != v:
                    return False
            self._entries.update({k: (now + expiry, v) for k, v in values.items()})
            for k in remove:
                self._entries.pop(k, None)
            return True

    async def take(self, key: str) -> Optional[str]:
        return self._read(key, pop=True)

    async def drop(self, *keys: str) -> None:
        with self._lock:
            for k in keys:
                self._entries.pop(k, None)

    async def bump(self, key: str, amount: float = 1.0, *, ttl: int) -> float:
        expiry, now = _seconds(ttl), time.time()
        with self._lock:
            self._prune(now)
            entry = self._entries.get(key)
            total = (float(entry[1]) if entry is not None else 0.0) + amount
            self._entries[key] = (now + expiry, repr(total))
            return total

    async def claim(self, key: str, *, ttl: int) -> bool:
        expiry, now = _seconds(ttl), time.time()
        with self._lock:
            self._prune(now)
            if key in self._entries:
                return False
            self._entries[key] = (now + expiry, "1")
            return True

    async def hold(self, key: str, token: str, *, ttl: int) -> bool:
        expiry, now = _seconds(ttl), time.time()
        with self._lock:
            self._prune(now)
            entry = self._entries.get(key)
            if entry is not None and entry[1] != token:
                return False
            self._entries[key] = (now + expiry, token)
            return True


_REDIS_STATE = RedisEphemeralState()
_LOCAL_STATE = LocalEphemeralState()


def get_ephemeral_state() -> EphemeralState:
    return _REDIS_STATE if redis_configured() else _LOCAL_STATE


__all__ = ["EphemeralState", "LocalEphemeralState", "RedisEphemeralState", "get_ephemeral_state"]
