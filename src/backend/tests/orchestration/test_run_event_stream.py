"""Both run-event-log backends must resume and wake followers identically."""

from __future__ import annotations
from core.chat.projection.storage import chat_projection_codec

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


def _long_run_events(count):
    yield {"type": "run_started", "message_id": "m", "started_at": 1}
    for index in range(count):
        if index % 40 == 0:
            yield {"type": "tool_call", "tool_id": f"t{index}", "tool_name": "x", "tool_args": {}}
        elif index % 40 == 1:
            yield {"type": "tool_result", "tool_id": f"t{index - 1}", "result": {"n": index}}
        else:
            yield {"type": "content", "delta": f"{index} "}


@pytest.mark.asyncio
async def test_a_reconnect_reads_the_end_of_a_long_log_not_all_of_it(monkeypatch):
    client = fakeredis.aioredis.FakeRedis(decode_responses=True, protocol=2)
    monkeypatch.setattr("core.runs.events.store.get_redis", lambda **_kwargs: client)
    writer_process, codec = RedisRunEventStream(chat_projection_codec()), chat_projection_codec()
    expected = codec.new_projection("run")
    decoded = []
    original = RedisRunEventStream._decode
    monkeypatch.setattr(
        RedisRunEventStream,
        "_decode",
        staticmethod(lambda entries: decoded.append(len(out := original(entries))) or out),
    )
    for offset, event in enumerate(_long_run_events(600), start=1):
        await writer_process.append("run", {**event, "_offset": offset})
        expected = codec.fold_projection(expected, {**event, "_offset": offset})
        if offset not in (1, 63, 64, 65, 130, 599, 601):
            continue
        decoded.clear()
        state, cursor = await RedisRunEventStream(codec).capture("run")
        state.pop("_checkpoint_offset", None)
        assert state == expected
        assert cursor == (await client.xrevrange("jx:chat:run:run:events", count=1))[0][0]
        assert sum(decoded) <= 128


@pytest.mark.asyncio
async def test_a_checkpoint_older_than_the_tail_read_still_gets_every_event(monkeypatch):
    client = fakeredis.aioredis.FakeRedis(decode_responses=True, protocol=2)
    monkeypatch.setattr("core.runs.events.store.get_redis", lambda **_kwargs: client)
    stream = RedisRunEventStream(chat_projection_codec())
    await stream.append("run", {"type": "run_started", "message_id": "m", "_offset": 1})
    for offset in range(2, 402):  # Entries another writer added without a checkpoint.
        data = f'{{"type": "content", "delta": "x", "_offset": {offset}, "event_offset": {offset}}}'
        await client.xadd("jx:chat:run:run:events", {"data": data})
    state, _cursor = await stream.capture("run")
    assert state["event_offset"] == 401
    assert state["blocks"] == [{"kind": "text", "content": "x" * 400}]
