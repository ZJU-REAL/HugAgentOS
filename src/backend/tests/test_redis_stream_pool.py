"""Redis clients are per event loop; blocking chat-stream reads use their own pool."""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from weakref import WeakKeyDictionary

import pytest

import core.foundation.infra.redis as redis_module
import core.runs.events.store as run_events


@pytest.fixture
def created(monkeypatch):
    clients = []

    class _Client:
        def __init__(self, max_connections) -> None:
            self.owner = asyncio.get_running_loop()
            self.max_connections = max_connections
            self.closed = False
            clients.append(self)

        async def aclose(self) -> None:
            assert asyncio.get_running_loop() is self.owner
            self.closed = True

    redis = SimpleNamespace(url="redis://example.invalid:6379/0", password="", socket_timeout=30)
    monkeypatch.setattr(redis_module, "settings", SimpleNamespace(redis=redis))
    monkeypatch.setattr(
        redis_module.aioredis,
        "from_url",
        lambda *args, **kwargs: _Client(kwargs["max_connections"]),
    )
    monkeypatch.setattr(redis_module, "_redis_pools", WeakKeyDictionary())
    monkeypatch.setattr(redis_module, "_stream_pools", WeakKeyDictionary())
    return clients


def test_redis_client_is_scoped_and_closed_per_event_loop(created):
    async def _run() -> None:
        assert redis_module.get_redis() is redis_module.get_redis()
        await redis_module.close_redis()

    threads = [threading.Thread(target=lambda: asyncio.run(_run())) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(created) == 2 and created[0].owner is not created[1].owner
    assert all(client.closed for client in created)


def test_blocking_pool_is_separate_and_both_are_closed(created):
    async def _run() -> None:
        general = redis_module.get_redis()
        blocking = redis_module.get_redis(blocking=True)
        assert general is not blocking
        assert blocking is redis_module.get_redis(blocking=True)
        await redis_module.close_redis()

    asyncio.run(_run())

    assert len(created) == 2
    assert created[0].max_connections != created[1].max_connections
    assert all(client.closed for client in created)


def test_only_the_tailing_read_uses_the_blocking_pool(monkeypatch):
    asked = []

    class _Empty:
        async def xread(self, *args, **kwargs):
            return []

        async def xrevrange(self, *args, **kwargs):
            return []

    def get_redis(blocking=False):
        asked.append(blocking)
        return _Empty()

    monkeypatch.setattr(run_events, "get_redis", get_redis)
    monkeypatch.setattr(run_events, "redis_configured", lambda: True)
    stream = run_events.get_run_event_stream()
    assert asyncio.run(stream.wait("run", after="", limit=1, timeout_ms=1)) == []
    assert asyncio.run(stream.last_write_ms("run")) is None
    assert asked == [True, False]


def test_cursor_grammar_is_shared_by_both_backends():
    assert run_events.cursor_millis("1788745632008-0") == 1788745632008
    assert run_events.cursor_millis("nonsense") is None
    assert run_events.next_cursor("17-3") == "17-4"
    assert run_events.next_cursor("no-dash-number") == "no-dash-number"
