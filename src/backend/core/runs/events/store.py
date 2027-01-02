"""The per-run event log behind SSE following and resume (Redis Streams or in-process)."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections import deque
from copy import deepcopy
from dataclasses import dataclass, field
from itertools import islice
from typing import Any, Callable, Dict, List, Optional, Protocol, Tuple, runtime_checkable

from core.foundation.infra.failures import record_best_effort_failure
from core.foundation.infra.redis import get_redis, redis_configured
from core.runs.constants import EVENT_CURSOR_START
from redis.exceptions import WatchError

MAXLEN = 5000
Entry = Tuple[str, Dict[str, Any]]
_REDIS_KEY = "jx:chat:run:{run_id}:events"
_RESET_TYPES = frozenset({"run_started", "steer_applied"})


def next_cursor(cursor: str) -> str:
    if "-" not in cursor:
        return cursor
    stamp, seq = cursor.split("-", 1)
    try:
        return f"{stamp}-{int(seq) + 1}"
    except ValueError:
        return cursor


def cursor_millis(cursor: str) -> Optional[int]:
    try:
        return int(str(cursor).split("-", 1)[0])
    except (AttributeError, ValueError):
        return None


def sort_key(cursor: str) -> Tuple[int, int]:
    if not cursor:
        return (-1, -1)
    stamp, _, seq = cursor.partition("-")
    try:
        return (int(stamp), int(seq or 0))
    except ValueError:
        return (-1, -1)


@dataclass(frozen=True)
class ProjectionCodec:
    """How the log's owner folds events into the projection kept beside it."""

    new_projection: Callable[[str], dict[str, Any]]
    fold_projection: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]
    affected_tools: Callable[[dict[str, Any], dict[str, Any]], set[int]]
    encode_checkpoint: Callable[..., dict[str, str]]
    decode_checkpoint: Callable[..., dict[str, Any] | None]


@runtime_checkable
class RunEventStream(Protocol):
    async def append(self, run_id: str, event: Dict[str, Any]) -> None: ...
    async def capture(self, run_id: str) -> Tuple[Optional[Dict[str, Any]], str]: ...
    async def read(self, run_id: str, *, after: str = EVENT_CURSOR_START, limit: Optional[int] = None) -> List[Entry]: ...
    async def wait(self, run_id: str, *, after: str, limit: int, timeout_ms: int) -> List[Entry]: ...
    async def last_write_ms(self, run_id: str) -> Optional[int]: ...
    async def expire(self, run_id: str, ttl: int) -> None: ...
    async def clear(self, run_id: str) -> None: ...


# XADD only while the stream's tail is still ARGV[1]; nil otherwise. Trims
# like ``xadd(maxlen=...)`` does (approximately).
_APPEND_AT_TAIL = """
local tail = redis.call('XREVRANGE', KEYS[1], '+', '-', 'COUNT', 1)
local last = ''
if tail[1] then last = tail[1][1] end
if last ~= ARGV[1] then return false end
return redis.call('XADD', KEYS[1], 'MAXLEN', '~', ARGV[3], '*', 'data', ARGV[2])
"""

def _checkpoint_interval() -> int:
    """A projection checkpoint is written at least once every this many event offsets,
    always before the log can trim an event the last one does not hold."""
    return min(64, max(1, MAXLEN // 2))


def redis_stream_key(run_id: str) -> str:
    return _REDIS_KEY.format(run_id=run_id)


@dataclass
class _RunCache:
    """What this process last appended to one run.

    The projection folded through it, the stream entry it became, and what the
    next projection checkpoint must still write (events, tool cards, history
    since the last one).
    """

    projection: Dict[str, Any]
    version: str = ""
    pending: int = 0
    dirty_tools: set = field(default_factory=set)
    history_dirty: bool = False


class RedisRunEventStream:
    """Redis Streams backend with checkpoint projection and connection recovery."""

    def _key(self, run_id: str) -> str:
        return redis_stream_key(run_id)

    def _snapshot_key(self, run_id: str) -> str:
        return f"jx:chat:run:{run_id}:projection"

    @staticmethod
    def _decode(entries: Any) -> List[Entry]:
        decoded: List[Entry] = []
        for cursor, fields in entries or ():
            if isinstance(cursor, bytes):
                cursor = cursor.decode()
            raw = fields.get("data") if isinstance(fields, dict) else None
            if raw is None:
                continue
            try:
                decoded.append((str(cursor), json.loads(raw)))
            except (TypeError, ValueError):
                continue
        return decoded

    def __init__(self, projection: ProjectionCodec) -> None:
        self.projection = projection
        self._runs: Dict[str, _RunCache] = {}
        self._script: Any = None

    def _append_at_tail(self) -> Any:
        """The tail-checked append script, registered once per Redis client."""
        client = get_redis()
        script = self._script
        if script is None or script.registered_client is not client:
            script = self._script = client.register_script(_APPEND_AT_TAIL)
        return script

    def _fold(
        self, cached: Optional[_RunCache], previous: Dict[str, Any], event: Dict[str, Any]
    ) -> Tuple[_RunCache, bool]:
        """Fold *event* into *previous*: (the run's next cache entry, checkpoint due).

        ``cached`` is this process's entry for the run when *previous* is its
        projection; None when *previous* was just captured from Redis.
        """
        if cached is None:
            count = 1
            dirty = set(range(len(previous["tools"])))
            history_dirty = True
        else:
            count = cached.pending + 1
            dirty = set(cached.dirty_tools)
            history_dirty = cached.history_dirty
        offset = int(event.get("_offset") or 0)
        if offset and offset <= previous["event_offset"]:
            raise ValueError("run event offset must advance")
        state = self.projection.fold_projection(previous, event)
        if event.get("type") in _RESET_TYPES:
            dirty = self.projection.affected_tools(state, event)
        else:
            dirty.update(self.projection.affected_tools(state, event))
        if len(state["tools"]) > len(previous["tools"]):
            dirty.update(range(len(previous["tools"]), len(state["tools"])))
        history_dirty = history_dirty or event.get("type") in _RESET_TYPES
        distance = offset - previous.get("_checkpoint_offset", 0) if offset else count
        checkpoint = distance >= _checkpoint_interval() or event.get("type") in {
            "run_started",
            "steer_applied",
            "__terminal__",
        }
        if checkpoint:
            state["_checkpoint_offset"] = offset
        folded = _RunCache(state, pending=count, dirty_tools=dirty, history_dirty=history_dirty)
        return folded, checkpoint

    def _remember(self, run_id: str, folded: _RunCache, version: Any, checkpoint: bool) -> None:
        folded.version = version.decode() if isinstance(version, bytes) else str(version)
        if checkpoint:
            folded.pending, folded.dirty_tools, folded.history_dirty = 0, set(), False
        self._runs[run_id] = folded

    async def append(self, run_id: str, event: Dict[str, Any]) -> None:
        """Append one event and keep the projection checkpoint aligned with the log.

        The common case is one round trip. The worker is the single writer
        under its lease, so the stream's tail is usually the entry this process
        appended last: the event is folded into the cached projection and added
        by a script that first checks, inside Redis, that the tail is still that
        entry. Anything else — a terminal marker another process wrote, a cold
        cache, or a projection checkpoint falling due (it must match the log
        exactly) — takes the watched path below, which captures and retries.
        """
        event = {**event, "event_offset": int(event.get("_offset") or 0)}
        data = json.dumps(event, ensure_ascii=False)
        cached = self._runs.get(run_id)
        if cached is not None:
            try:
                folded, checkpoint = self._fold(cached, cached.projection, event)
                added = None
                if not checkpoint:
                    added = await self._append_at_tail()(
                        keys=[self._key(run_id)],
                        args=[cached.version, data, MAXLEN],
                    )
            except BaseException:
                self._runs.pop(run_id, None)
                raise
            if added is not None:
                self._remember(run_id, folded, added, False)
                return
        for attempt in range(8):
            if attempt:
                await asyncio.sleep(min(0.005 * 2**attempt, 0.1))
            async with get_redis().pipeline(transaction=True) as pipe:
                try:
                    await pipe.watch(self._key(run_id))
                    latest = self._decode(await pipe.xrevrange(self._key(run_id), count=1))
                    version = latest[0][0] if latest else EVENT_CURSOR_START
                    cached = self._runs.get(run_id)
                    if cached is None or cached.version != version:
                        cached = None
                        previous, captured_version = await self.capture(run_id)
                        if captured_version != version:
                            continue
                        previous = previous or self.projection.new_projection(run_id)
                    else:
                        previous = cached.projection
                    folded, checkpoint = self._fold(cached, previous, event)
                    pipe.multi()
                    pipe.xadd(self._key(run_id), {"data": data}, maxlen=MAXLEN)
                    if checkpoint:
                        pipe.hset(
                            self._snapshot_key(run_id),
                            mapping=self.projection.encode_checkpoint(
                                folded.projection,
                                folded.dirty_tools,
                                history_dirty=folded.history_dirty,
                            ),
                        )
                    result = await pipe.execute()
                    self._remember(run_id, folded, result[0], checkpoint)
                    return
                except WatchError:
                    continue
                except BaseException:
                    self._runs.pop(run_id, None)
                    raise
        raise RuntimeError(f"Run {run_id}: event append exceeded 8 transaction conflicts")

    async def capture(self, run_id: str) -> Tuple[Optional[Dict[str, Any]], str]:
        """The projection up to the log's last entry, and that entry's cursor.

        Checkpoint and log are read in one transaction. The events after the
        checkpoint are the newest few entries, so only the log's tail is read,
        whatever the run's length; the whole log is read only when that tail
        does not reach back to the checkpoint.
        """
        # Every event after a checkpoint, with room to spare.
        tail = 2 * _checkpoint_interval()
        state, decoded, complete = await self._checkpoint_and_log(run_id, tail=tail)
        if not complete:
            state, decoded, _ = await self._checkpoint_and_log(run_id, tail=None)
        if state is not None:
            floor = state["event_offset"]
            state["_checkpoint_offset"] = floor
            for _, event in decoded:
                if int(event.get("_offset") or 0) > floor:
                    state = self.projection.fold_projection(state, event)
        return state, decoded[-1][0] if decoded else EVENT_CURSOR_START

    async def _checkpoint_and_log(
        self, run_id: str, *, tail: Optional[int]
    ) -> Tuple[Optional[Dict[str, Any]], List[Entry], bool]:
        """(checkpoint, log entries oldest first, whether every event after it is there)."""
        async with get_redis().pipeline(transaction=True) as pipe:
            pipe.hgetall(self._snapshot_key(run_id))
            if tail is None:
                pipe.xrange(self._key(run_id), min="-", max="+")
            else:
                pipe.xrevrange(self._key(run_id), max="+", min="-", count=tail)
            raw, entries = await pipe.execute()
        state = self.projection.decode_checkpoint(raw)
        if tail is None:
            return state, self._decode(entries), True
        decoded = self._decode(reversed(entries or ()))
        if len(entries or ()) < tail:
            return state, decoded, True
        # Offsets only grow along the log: one at or before the checkpoint proves the
        # entries left out are older still. Without a checkpoint only the cursor is needed.
        reached = bool(decoded) and (
            state is None or 0 < int(decoded[0][1].get("_offset") or 0) <= state["event_offset"]
        )
        return state, decoded, reached

    async def read(self, run_id: str, *, after: str = EVENT_CURSOR_START, limit: Optional[int] = None) -> List[Entry]:
        return self._decode(await get_redis().xrange(
            self._key(run_id), min="-" if after == EVENT_CURSOR_START else next_cursor(after), max="+", count=limit,
        ))

    async def wait(self, run_id: str, *, after: str, limit: int, timeout_ms: int) -> List[Entry]:
        redis = get_redis(blocking=True)
        try:
            result = await redis.xread({self._key(run_id): after or "0-0"}, count=limit, block=timeout_ms)
        except Exception:
            await self._drop_connections(redis)
            raise
        for _name, entries in result or ():
            return self._decode(entries)
        return []

    @staticmethod
    async def _drop_connections(redis: Any) -> None:
        try:
            await redis.connection_pool.disconnect(inuse_connections=False)
        except Exception as fallback_error:  # noqa: BLE001
            record_best_effort_failure("core.runs.events.store:_drop_connections", fallback_error)

    async def last_write_ms(self, run_id: str) -> Optional[int]:
        entries = await get_redis().xrevrange(self._key(run_id), max="+", min="-", count=1)
        if not entries:
            return None
        cursor = entries[0][0]
        return cursor_millis(cursor.decode() if isinstance(cursor, bytes) else cursor)

    async def expire(self, run_id: str, ttl: int) -> None:
        self._runs.pop(run_id, None)
        async with get_redis().pipeline(transaction=True) as pipe:
            pipe.expire(self._key(run_id), ttl)
            pipe.expire(self._snapshot_key(run_id), ttl)
            await pipe.execute()

    async def clear(self, run_id: str) -> None:
        self._runs.pop(run_id, None)
        await get_redis().delete(self._key(run_id), self._snapshot_key(run_id))


class _RunLog:
    __slots__ = ("entries", "expires_at", "last_millis", "sequence", "waiters", "projection", "lock")

    def __init__(self) -> None:
        self.entries: deque[Entry] = deque(maxlen=MAXLEN)
        self.projection = None
        self.lock = threading.RLock()
        self.expires_at: Optional[float] = None
        self.last_millis = self.sequence = 0
        self.waiters: List[Tuple[asyncio.AbstractEventLoop, asyncio.Event]] = []

    def mint(self) -> str:
        millis = max(int(time.time() * 1000), self.last_millis)
        self.sequence = self.sequence + 1 if millis == self.last_millis else 0
        self.last_millis = millis
        return f"{millis}-{self.sequence}"

    def since(self, after: str, limit: Optional[int]) -> List[Entry]:
        """Entries after *after*, oldest first.

        Cursors are minted in order, so the entries after a cursor are a
        suffix of the log: a follower near the tail touches only what is new,
        and a read from the start touches only what it returns.
        """
        with self.lock:
            if not after:
                return list(islice(self.entries, limit)) if limit else list(self.entries)
            floor = sort_key(after)
            found: List[Entry] = []
            for entry in reversed(self.entries):
                if sort_key(entry[0]) <= floor:
                    break
                found.append(entry)
            found.reverse()
            return found[:limit] if limit else found


class LocalRunEventStream:
    """In-process backend for deployments without Redis."""

    def __init__(self, projection: ProjectionCodec) -> None:
        self.projection = projection
        self._logs: Dict[str, _RunLog] = {}

    def _sweep(self, now: float) -> None:
        for run_id in [
            run_id
            for run_id, log in self._logs.items()
            if log.expires_at is not None and log.expires_at <= now
        ]:
            self._logs.pop(run_id, None)

    def _log(self, run_id: str, *, create: bool) -> Optional[_RunLog]:
        now = time.time()
        log = self._logs.get(run_id)
        if log is not None and log.expires_at is not None and log.expires_at <= now:
            self._logs.pop(run_id, None)
            log = None
        if log is None and create:
            # Other runs' expired logs go when a new one arrives: that is what
            # bounds memory, and it keeps every read O(1) in the number of runs.
            self._sweep(now)
            log = self._logs[run_id] = _RunLog()
        return log

    async def append(self, run_id: str, event: Dict[str, Any]) -> None:
        log = self._log(run_id, create=True)
        event = {**event, "event_offset": int(event.get("_offset") or 0)}
        with log.lock:
            log.projection = self.projection.fold_projection(log.projection or self.projection.new_projection(run_id), event)
            log.entries.append((log.mint(), event))
            waiters, log.waiters = log.waiters, []
        for loop, ready in waiters:
            try:
                loop.call_soon_threadsafe(ready.set)
            except RuntimeError:  # pragma: no cover
                continue

    async def capture(self, run_id: str) -> Tuple[Optional[Dict[str, Any]], str]:
        log = self._log(run_id, create=False)
        if log is None:
            return None, EVENT_CURSOR_START
        with log.lock:
            return deepcopy(log.projection), log.entries[-1][0] if log.entries else EVENT_CURSOR_START

    async def read(self, run_id: str, *, after: str = EVENT_CURSOR_START, limit: Optional[int] = None) -> List[Entry]:
        log = self._log(run_id, create=False)
        return log.since(after, limit) if log else []

    async def wait(self, run_id: str, *, after: str, limit: int, timeout_ms: int) -> List[Entry]:
        log = self._log(run_id, create=True)
        ready = asyncio.Event()
        waiter = (asyncio.get_running_loop(), ready)
        log.waiters.append(waiter)
        try:
            if found := log.since(after, limit):
                return found
            try:
                await asyncio.wait_for(ready.wait(), timeout_ms / 1000)
            except asyncio.TimeoutError:
                return []
            return log.since(after, limit)
        finally:
            if waiter in log.waiters:
                log.waiters.remove(waiter)

    async def last_write_ms(self, run_id: str) -> Optional[int]:
        log = self._log(run_id, create=False)
        return cursor_millis(log.entries[-1][0]) if (log and log.entries) else None

    async def expire(self, run_id: str, ttl: int) -> None:
        if (log := self._log(run_id, create=False)) is not None:
            log.expires_at = time.time() + ttl

    async def clear(self, run_id: str) -> None:
        self._logs.pop(run_id, None)


_REDIS_STREAM: RedisRunEventStream | None = None
_LOCAL_STREAM: LocalRunEventStream | None = None


def configure_projection(projection: ProjectionCodec) -> None:
    global _REDIS_STREAM, _LOCAL_STREAM
    if _REDIS_STREAM is None:
        _REDIS_STREAM = RedisRunEventStream(projection)
    if _LOCAL_STREAM is None:
        _LOCAL_STREAM = LocalRunEventStream(projection)


def get_run_event_stream() -> RunEventStream:
    stream = _REDIS_STREAM if redis_configured() else _LOCAL_STREAM
    if stream is None:
        raise RuntimeError("Run event projection has not been configured")
    return stream


__all__ = [
    "MAXLEN", "LocalRunEventStream", "RedisRunEventStream", "RunEventStream",
    "cursor_millis", "get_run_event_stream", "next_cursor", "redis_stream_key",
]
