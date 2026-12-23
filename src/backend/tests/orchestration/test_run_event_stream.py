"""Both run-event-log backends must resume and wake followers identically."""

from __future__ import annotations
from core.chat.projection.codec import chat_projection_codec

import asyncio
import threading
import time

import fakeredis.aioredis
import pytest
from core.runs.events.store import LocalRunEventStream, RedisRunEventStream
from tests.clock_support import FAKEREDIS_CLOCK_MODULE, FakeClock


@pytest.fixture(params=["local", "redis"])
def stream(request, monkeypatch):
    if request.param == "local":
        return LocalRunEventStream(chat_projection_codec())
    client = fakeredis.aioredis.FakeRedis(decode_responses=True, protocol=2)
    monkeypatch.setattr('core.runs.events.store.get_redis', lambda **_kwargs: client)
    monkeypatch.setattr("core.runs.events.store.redis_configured", lambda: True)
    return RedisRunEventStream(chat_projection_codec())


async def _seed(stream, run_id, count):
    for offset in range(1, count + 1):
        await stream.append(run_id, {"type": "content", "_offset": offset})
    return await stream.read(run_id)


@pytest.mark.asyncio
async def test_read_after_a_cursor_excludes_what_was_seen(stream):
    """This is resume: a reconnecting follower must not replay what it already got."""
    entries = await _seed(stream, "run", 3)
    after_first = await stream.read("run", after=entries[0][0])
    assert [event["_offset"] for _cursor, event in after_first] == [2, 3]
    assert await stream.read("run", after=entries[-1][0]) == []


@pytest.mark.asyncio
async def test_wait_wakes_on_a_later_append(stream):
    entries = await _seed(stream, "run", 1)

    async def writer():
        await asyncio.sleep(0.2)
        await stream.append("run", {"type": "content", "_offset": 2})

    task = asyncio.create_task(writer())
    started = time.monotonic()
    batch = await stream.wait("run", after=entries[-1][0], limit=10, timeout_ms=3000)
    waited = time.monotonic() - started
    await task

    assert [event["_offset"] for _cursor, event in batch] == [2]
    assert waited < 1.0, f"should wake on the append, waited {waited:.2f}s"


@pytest.mark.asyncio
async def test_wait_gives_up_quietly_on_a_silent_run(stream):
    entries = await _seed(stream, "run", 1)
    started = time.monotonic()
    assert await stream.wait("run", after=entries[-1][0], limit=10, timeout_ms=300) == []
    assert time.monotonic() - started >= 0.25


@pytest.mark.asyncio
async def test_clear_drops_a_crashed_runs_projection(stream):
    await _seed(stream, "run", 2)
    await stream.clear("run")
    assert await stream.read("run") == []
    assert await stream.last_write_ms("run") is None


@pytest.mark.asyncio
async def test_expire_eventually_removes_the_log(stream, monkeypatch):
    clock = FakeClock().install(monkeypatch, "core.runs.events.store", FAKEREDIS_CLOCK_MODULE)
    await _seed(stream, "run", 1)
    await stream.expire("run", 1)
    assert await stream.read("run") != []
    clock.advance(1.1)
    assert await stream.read("run") == []


@pytest.mark.asyncio
async def test_cursors_stay_ordered_across_many_appends(stream):
    """Same-millisecond appends must still resume in order, not collapse."""
    entries = await _seed(stream, "run", 50)
    cursors = [cursor for cursor, _event in entries]
    assert len(set(cursors)) == 50
    for earlier, later in zip(cursors, cursors[1:]):
        assert await stream.read("run", after=earlier, limit=1) != []
        assert earlier != later


@pytest.mark.asyncio
async def test_local_wait_wakes_from_another_event_loop():
    """Sub-agents run on their own loop, so the writer often is not the reader's."""
    stream = LocalRunEventStream(chat_projection_codec())
    entries = await _seed(stream, "run", 1)

    def writer():
        async def run():
            await asyncio.sleep(0.2)
            await stream.append("run", {"type": "content", "_offset": 2})

        asyncio.run(run())

    threading.Thread(target=writer, daemon=True).start()
    started = time.monotonic()
    batch = await stream.wait("run", after=entries[-1][0], limit=10, timeout_ms=3000)
    waited = time.monotonic() - started

    assert [event["_offset"] for _cursor, event in batch] == [2]
    assert waited < 1.0, f"cross-loop wake took {waited:.2f}s"
