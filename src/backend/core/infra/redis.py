"""Event-loop-local Redis clients for session storage."""
from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass, field
from weakref import WeakKeyDictionary

import redis.asyncio as aioredis
from core.config.settings import settings
from core.infra.logging import get_logger

logger = get_logger(__name__)

# Two pools per event loop. General traffic is short request/response commands
# (session lookups, locks, ticket stores). A chat-stream follower sits in
# `XREAD BLOCK 5000` and immediately re-issues, so one live SSE follower occupies
# ~one connection continuously. In a shared pool, concurrent viewers would starve
# login and every other API call: redis-py raises `MaxConnectionsError` at once
# rather than queueing.
_GENERAL_MAX_CONNECTIONS = 100
_STREAM_MAX_CONNECTIONS = 200
# Seconds an idle connection may sit before redis-py pings it ahead of the next command.
_HEALTH_CHECK_INTERVAL_SECONDS = 30

_redis_pools: WeakKeyDictionary[asyncio.AbstractEventLoop, aioredis.Redis] = (
    WeakKeyDictionary()
)
_stream_pools: WeakKeyDictionary[asyncio.AbstractEventLoop, aioredis.Redis] = (
    WeakKeyDictionary()
)


def redis_configured() -> bool:
    """Whether this deployment has a Redis to talk to.

    The single predicate every store-agnostic seam branches on
    (:mod:`core.infra.ephemeral`, :mod:`core.runs.events.store`). A
    deployment without Redis — the desktop's single-process backend — leaves
    ``REDIS_URL`` empty and those seams use their in-process backend instead.
    """
    return bool(settings.redis.url.strip())


def _client_options() -> dict:
    """URL and connection options every client of the configured Redis is built with."""
    if not redis_configured():
        # Store-agnostic seams pick their in-process backend from redis_configured()
        # before reaching here; arriving with no URL means a caller bypassed one.
        raise RuntimeError(
            'REDIS_URL is not configured; use core.infra.ephemeral / core.runs.events.store instead of get_redis()'
        )
    # redis-py 8.0 defaults socket_timeout to 5s, which equals the chat-stream
    # follower's `XREAD BLOCK 5000`: the timeout would fire on every idle window
    # ("Timeout reading from redis", connection churn). Pin an explicit timeout
    # that stays well above any BLOCK we issue.
    return {
        "url": settings.redis.url,
        "password": settings.redis.password or None,  # redis-py lets the URL's own password win
        "decode_responses": True,
        "socket_timeout": settings.redis.socket_timeout,
        "socket_keepalive": True,
        "health_check_interval": _HEALTH_CHECK_INTERVAL_SECONDS,
    }


def create_sync_client(**overrides):
    """A synchronous client of the configured Redis, for code that runs on its own
    thread outside every event loop (the per-loop pools of :func:`get_redis` cannot
    serve it). ``overrides`` replace the shared connection options. The caller owns
    and closes it."""
    import redis

    return redis.Redis.from_url(**{**_client_options(), **overrides})


def _url_without_credentials() -> str:
    """The configured address for logs: no userinfo, no query (redis-py also reads
    ``?password=`` there)."""
    return settings.redis.url.partition("?")[0].rpartition("@")[2]


def _get_pooled(
    pools: "WeakKeyDictionary[asyncio.AbstractEventLoop, aioredis.Redis]",
    *,
    max_connections: int,
    role: str,
) -> aioredis.Redis:
    loop = asyncio.get_running_loop()
    with process_state().redis_pools_lock:
        existing = pools.get(loop)
        if existing is not None:
            return existing
        client = aioredis.from_url(**_client_options(), max_connections=max_connections)
        pools[loop] = client
        logger.info(
            "redis_pool_created",
            url=_url_without_credentials(),
            socket_timeout=settings.redis.socket_timeout,
            backend="redis",
            role=role,
            max_connections=max_connections,
            event_loop=id(loop),
        )
        return client


def get_redis(*, blocking: bool = False) -> aioredis.Redis:
    """Get or create the Redis client owned by the current event loop.

    ``blocking=True`` returns the pool reserved for commands that park on the
    connection (the chat-stream follower's ``XREAD BLOCK``). It stays one function
    so that redirecting Redis (in a test, or behind a different backend) needs one
    seam and cannot leave the two pools pointing at different servers.

    redis-py async connections bind to the loop that first uses them, and sub-agents
    run in dedicated thread-local loops: one process-wide client eventually raises
    ``Future attached to a different loop``.

    Only call this where Redis is known to be configured. There is deliberately no
    imitation Redis to fall back on: it would have to track redis-py's wire protocol,
    and a mismatch shows up as a silent stall rather than a clear failure.
    """
    if blocking:
        return _get_pooled(
            _stream_pools, max_connections=_STREAM_MAX_CONNECTIONS, role="stream"
        )
    return _get_pooled(
        _redis_pools, max_connections=_GENERAL_MAX_CONNECTIONS, role="general"
    )


async def close_redis() -> None:
    """Close every Redis client owned by the current event loop."""
    loop = asyncio.get_running_loop()
    with process_state().redis_pools_lock:
        clients = [
            pools.pop(loop, None) for pools in (_redis_pools, _stream_pools)
        ]
    for client in clients:
        if client is not None:
            await client.aclose()
    logger.info("redis_pool_closed", event_loop=id(loop))


@dataclass
class RedisState:
    redis_pools_lock: object = field(default_factory=lambda: threading.Lock())


_STATE = RedisState()


def process_state() -> RedisState:
    return _STATE
