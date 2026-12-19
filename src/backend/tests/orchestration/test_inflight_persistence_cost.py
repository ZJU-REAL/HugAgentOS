"""In-flight persistence and the run event log cost what changed, not the whole turn.

The worker refreshes the assistant row while a run streams. These tests drive the real
``consume_chunk`` / ``snapshots`` / ``inflight_draft`` code with the database write replaced by a
recorder, and count what each write carries, so the cost properties are pinned by call counts:

* events that persist nothing never write;
* one tool cycle writes twice (the response that opens the call, the canonical result), each time
  only the columns that changed;
* a finished card and a recorded step are made storable once, however many writes follow;
* the row is never ahead of its stored event offset for what the UI renders.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import fakeredis.aioredis
import pytest

import core.chat.runtime.chunks as chunks
import core.chat.runtime.inflight_draft as inflight_draft
import core.chat.runtime.snapshots as snapshots
import core.chat.runtime.worker as worker
import core.runs.events.store as store
import core.runs.journal as run_journal
from core.chat.compaction.budget_checkpoint import ContextStopCheckpoint
from core.chat.projection.codec import chat_projection_codec
from core.chat.runtime.turn_state import TurnState
from core.chat.tool_log import SegmentRecorder
from core.runs.events.store import LocalRunEventStream, RedisRunEventStream


class _Offsets:
    def __init__(self):
        self.last = 0

    async def prove_ownership(self):
        return None


def _turn() -> TurnState:
    turn = TurnState(chat_id="c", context={}, message_id="m1", model_name="x", run_id="r", user_id="u")
    turn.owner = "o"
    turn.current_message_id = "m1"
    turn.segments = SegmentRecorder()
    turn.offsets = _Offsets()
    turn.journal = SimpleNamespace(append_operation=lambda *_args, **_kwargs: None)
    turn.published = []

    async def emit(event, terminal=False):
        turn.offsets.last += 1
        turn.published.append((turn.offsets.last, event))

    turn.emit = emit
    return turn


@pytest.fixture
def writes(monkeypatch):
    recorded = []

    def write_row(run_id, owner, write):
        recorded.append(write)
        return True

    monkeypatch.setattr(inflight_draft, "write_row", write_row)
    return recorded


def _assistant(*call_ids, text=""):
    blocks = [{"type": "text", "text": text}] if text else []
    blocks += [{"type": "tool_call", "id": cid, "name": "search", "input": "{}"} for cid in call_ids]
    return {"type": "model_step", "step": {"schema": 1, "kind": "assistant", "blocks": blocks}}


def _result_step(cid, output="x" * 1000):
    return {
        "type": "model_step",
        "step": {
            "schema": 1,
            "kind": "tool_result",
            "blocks": [{"type": "tool_result", "id": cid, "name": "search", "output": output, "state": "success"}],
        },
    }


def _tool_call(cid):
    return {"type": "tool_call", "tool_name": "search", "tool_args": {"q": cid}, "tool_id": cid}


def _tool_result(cid):
    return {"type": "tool_result", "tool_name": "search", "result": {"hits": cid}, "tool_id": cid}


async def _cycle(turn, cid):
    for chunk in (
        {"type": "model_dispatch"},
        {"type": "content", "delta": f"looking up {cid}. "},
        _tool_call(cid),
        _assistant(cid, text=f"looking up {cid}. "),
        {"type": "tool_progress", "tool_id": cid, "message": "running"},
        {"type": "context_usage", "used": 1},
        _result_step(cid),
        _tool_result(cid),
    ):
        await chunks.consume_chunk(turn, chunk)


@pytest.mark.asyncio
async def test_a_tool_cycle_writes_twice_and_only_what_changed(writes):
    turn = _turn()
    await _cycle(turn, "c1")
    assert len(writes) == 2
    opened, settled = writes
    # The response that opens the call carries the call's card, the step and the text before it.
    assert opened.groups == frozenset({"text", "cards", "steps"})
    assert [card["tool_id"] for card in opened.tool_calls] == ["c1"]
    assert "result" not in opened.tool_calls[0]
    # The canonical result is the barrier: only the step it records goes, replacing the
    # unknown-outcome result that closed the call while it ran.
    assert settled.groups == frozenset({"steps"})
    assert settled.tool_calls is None and [s["kind"] for s in settled.model_steps] == ["tool_result"]
    assert settled.steps_keep == 1
    # ... and it lands before the result is announced.
    result_offset = next(off for off, ev in turn.published if ev["type"] == "tool_result")
    assert settled.event_offset < result_offset

    await _cycle(turn, "c2")
    assert len(writes) == 5
    # The settled c1 card is durable before the next model round starts, and never ahead of
    # the event that settled it; that write carries the cards alone.
    dispatched = writes[2]
    assert dispatched.groups == frozenset({"cards"}) and dispatched.model_steps is None
    assert [card.get("status") for card in dispatched.tool_calls] == ["success"]
    assert dispatched.event_offset >= result_offset


@pytest.mark.asyncio
async def test_events_that_persist_nothing_never_write(writes):
    turn = _turn()
    await _cycle(turn, "c1")
    await snapshots._flush_pending(turn)  # the settled card
    before = len(writes)
    for chunk in (
        {"type": "tool_progress", "tool_id": "c1", "message": "x"},
        {"type": "context_usage", "used": 2},
        {"type": "plan_update", "title": "t", "steps": []},
        {"type": "tool_call_delta", "tool_name": "search", "tool_id": "c2", "arguments_delta": "{"},
        {"type": "heartbeat"},
    ):
        await chunks.consume_chunk(turn, chunk)
        await snapshots._flush_pending(turn)  # what the periodic checkpoint does
    assert len(writes) == before
    assert not turn.draft.dirty


@pytest.mark.asyncio
async def test_streamed_text_checkpoints_carry_only_the_text(writes):
    turn = _turn()
    await _cycle(turn, "c1")
    await snapshots._flush_pending(turn)
    await chunks.consume_chunk(turn, {"type": "content", "delta": "the answer"})
    await snapshots._flush_pending(turn)
    last = writes[-1]
    assert last.groups == frozenset({"text"})
    assert last.tool_calls is None and last.model_steps is None
    assert last.content.endswith("the answer")


@pytest.mark.asyncio
async def test_finished_cards_and_recorded_steps_are_made_storable_once(writes, monkeypatch):
    card_forms, step_forms = [], []
    original_card, original_step = inflight_draft._card_forms, inflight_draft.persistable_step
    monkeypatch.setattr(
        inflight_draft, "_card_forms", lambda card: card_forms.append(card["tool_id"]) or original_card(card)
    )
    monkeypatch.setattr(chunks, "persistable_step", lambda step: step_forms.append(1) or original_step(step))
    turn = _turn()
    for index in range(10):
        await _cycle(turn, f"c{index}")
    await snapshots._flush_pending(turn)
    # Each card: once open, once settled. Each step: once.
    assert sorted(card_forms) == sorted([f"c{i}" for i in range(10)] * 2)
    assert len(step_forms) == 20
    assert len(writes) == 2 + 9 * 3 + 1


@pytest.mark.asyncio
async def test_a_new_message_gets_every_column_and_a_failed_write_is_retried(monkeypatch):
    attempts = []

    def write_row(run_id, owner, write):
        attempts.append(write)
        if len(attempts) == 1:
            raise RuntimeError("db down")
        return True

    monkeypatch.setattr(inflight_draft, "write_row", write_row)
    turn = _turn()
    await chunks.consume_chunk(turn, {"type": "content", "delta": "hi"})
    await snapshots._flush_pending(turn)
    await snapshots._flush_pending(turn)
    assert [w.groups for w in attempts] == [frozenset({"text", "cards", "steps"})] * 2
    turn.current_message_id = "m2"  # a steer's next segment
    await chunks.consume_chunk(turn, {"type": "content", "delta": "more"})
    await snapshots._flush_pending(turn)
    assert attempts[-1].groups == frozenset({"text", "cards", "steps"})
    assert attempts[-1].message_id == "m2"


@pytest.mark.asyncio
async def test_an_undurable_result_is_never_announced(monkeypatch):
    def write_row(run_id, owner, write):
        return not any(step["kind"] == "tool_result" for step in write.model_steps or [])

    monkeypatch.setattr(inflight_draft, "write_row", write_row)
    turn = _turn()
    await chunks.consume_chunk(turn, _tool_call("c1"))
    await chunks.consume_chunk(turn, _assistant("c1"))
    with pytest.raises(RuntimeError):
        await chunks.consume_chunk(turn, _result_step("c1"))
    assert not any(ev["type"] == "tool_result" for _, ev in turn.published)


@pytest.mark.asyncio
async def test_the_checkpoint_does_not_hold_the_stream_while_its_write_lands(monkeypatch):
    import threading

    entered, release, landed = threading.Event(), threading.Event(), []

    def write_row(run_id, owner, write):
        if not landed:
            entered.set()
            release.wait(5)
        landed.append(write)
        return True

    monkeypatch.setattr(inflight_draft, "write_row", write_row)
    turn = _turn()
    await chunks.consume_chunk(turn, {"type": "content", "delta": "a"})
    checkpoint = asyncio.create_task(snapshots._flush_pending(turn))
    await asyncio.to_thread(entered.wait, 5)
    # The write is in flight; chunks keep flowing, including one that needs its own write.
    async with turn.state_lock:
        await chunks.consume_chunk(turn, {"type": "content", "delta": "b"})
    barrier = asyncio.create_task(_locked(turn, _tool_call("c1"), _assistant("c1")))
    await asyncio.sleep(0.05)
    assert not checkpoint.done() and not barrier.done()
    release.set()
    await asyncio.gather(checkpoint, barrier)
    # Writes land in capture order, each consistent with its own offset.
    assert [w.content for w in landed] == ["a", "ab"]
    assert landed[0].event_offset < landed[1].event_offset


async def _locked(turn, *chunk_list):
    for chunk in chunk_list:
        async with turn.state_lock:
            await chunks.consume_chunk(turn, chunk)


@pytest.mark.asyncio
async def test_cards_are_copied_off_the_event_loop(writes, monkeypatch):
    import threading

    threads = []
    original = inflight_draft._card_forms
    monkeypatch.setattr(
        inflight_draft, "_card_forms", lambda card: threads.append(threading.current_thread()) or original(card)
    )
    turn = _turn()
    await _cycle(turn, "c1")
    await snapshots._flush_pending(turn)
    assert threads and threading.main_thread() not in threads


_REAL_WRITE_ROW = inflight_draft.write_row


@pytest.mark.asyncio
async def test_inflight_record_is_stored_canonical(writes, monkeypatch):
    turn = _turn()
    await chunks.consume_chunk(turn, _tool_call("c1"))
    await chunks.consume_chunk(turn, _assistant("c1"))
    captured = {}

    class _Done(Exception):
        pass

    class _Statement:
        def where(self, *_args):
            return self

        def values(self, **values):
            captured.update(values)
            raise _Done

    class _Session:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def query(self, *_args):
            return self

        def filter(self, *_args):
            return self

        def with_for_update(self):
            return self

        def first(self):
            return ("r",)

        def execute(self, _statement):
            raise AssertionError("the values are built first")

    monkeypatch.setattr(inflight_draft, "update", lambda *_args: _Statement())
    monkeypatch.setattr(inflight_draft.engine, "SessionLocal", _Session)
    with pytest.raises(_Done):
        _REAL_WRITE_ROW("r", "o", writes[-1])
    # A call still running is stored closed with the unknown-outcome result, so a row left
    # behind by a run that dies replays as it stands.
    assert [step["kind"] for step in captured["model_steps"]] == ["assistant", "tool_result"]
    assert captured["model_steps"][1]["blocks"][0]["state"] == "interrupted"
    assert captured["tool_calls_display"][0]["tool_id"] == "c1"


# --- worker ownership check -------------------------------------------------------------


@pytest.mark.asyncio
async def test_one_ownership_read_serves_the_cancel_check(monkeypatch):
    from core.runs.events.writer import EventOffsets

    reads = []

    class _Journal:
        def require_lease(self, run_id, owner):
            reads.append(run_id)

    offsets = EventOffsets(_Journal(), "r", "o", lease_lost=asyncio.Event())
    turn = _turn()
    turn.offsets = offsets
    for _ in range(50):
        await worker._ensure_live(turn)
    assert len(reads) == 1


@pytest.mark.asyncio
async def test_a_lost_lease_tells_a_terminal_verdict_from_a_takeover(monkeypatch):
    from core.runs.events.writer import EventOffsets

    class _Journal:
        def require_lease(self, run_id, owner):
            raise run_journal.RunLeaseLost(run_id)

    turn = _turn()
    turn.offsets = EventOffsets(_Journal(), "r", "o", lease_lost=asyncio.Event())
    verdict = {"terminal": True}
    monkeypatch.setattr(worker.runtime, "is_run_cancelled", lambda _run_id: verdict["terminal"])
    with pytest.raises(asyncio.CancelledError):
        await worker._ensure_live(turn)
    verdict["terminal"] = False
    turn.offsets._proven_at = 0.0
    with pytest.raises(run_journal.RunLeaseLost):
        await worker._ensure_live(turn)


# --- run event log ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_local_log_reads_touch_only_what_they_return(monkeypatch):
    stream = LocalRunEventStream(chat_projection_codec())
    for offset in range(1, store.MAXLEN + 1):
        await stream.append("run", {"type": "heartbeat", "_offset": offset})
    entries = await stream.read("run")
    parsed = []
    original = store.sort_key
    monkeypatch.setattr(store, "sort_key", lambda cursor: parsed.append(cursor) or original(cursor))
    first = await stream.read("run", limit=1)
    assert first == entries[:1] and parsed == []
    tail = await stream.read("run", after=entries[-3][0])
    assert tail == entries[-2:]
    assert len(parsed) <= 4


@pytest.mark.asyncio
async def test_redis_append_is_one_round_trip_while_this_process_owns_the_tail(monkeypatch):
    client = fakeredis.aioredis.FakeRedis(decode_responses=True, protocol=2)
    monkeypatch.setattr(store, "get_redis", lambda **_kwargs: client)
    stream = RedisRunEventStream(chat_projection_codec())
    watched = []
    original_pipeline = client.pipeline

    def pipeline(*args, **kwargs):
        pipe = original_pipeline(*args, **kwargs)
        original_watch = pipe.watch

        async def watch(*keys):
            watched.append(keys)
            return await original_watch(*keys)

        pipe.watch = watch
        return pipe

    monkeypatch.setattr(client, "pipeline", pipeline)
    registered = []
    original_register = client.register_script
    monkeypatch.setattr(
        client, "register_script", lambda script: registered.append(1) or original_register(script)
    )
    for offset in range(1, 71):
        await stream.append("run", {"type": "content", "delta": "x", "_offset": offset})
    # The cold first append and the projection checkpoint (every 64) take the watched path;
    # the rest are one scripted round trip each, through a script registered once.
    assert len(watched) == 2
    assert registered == [1]
    assert [e["_offset"] for _, e in await stream.read("run")] == list(range(1, 71))

    # Another process writes past us (a terminal marker): our stale event is rejected, not
    # appended after it, exactly as on the watched path.
    await client.xadd(store.redis_stream_key("run"), {"data": '{"type": "__terminal__", "_offset": 99}'})
    with pytest.raises(ValueError):
        await stream.append("run", {"type": "content", "delta": "late", "_offset": 71})
    assert [e["_offset"] for _, e in await stream.read("run")][-1] == 99
    state, _ = await stream.capture("run")
    assert state is not None and state["event_offset"] == 99


# --- context-budget checkpoint ----------------------------------------------------------


def test_context_stop_checkpoint_keeps_text_without_quadratic_copies():
    checkpoint = ContextStopCheckpoint()
    for _ in range(1000):
        checkpoint.observe({"type": "content", "delta": "ab"})
    assert len(checkpoint._parts) == 1000
    assert checkpoint.content == "ab" * 1000
    checkpoint.observe({"type": "content_replace", "content": "new"})
    checkpoint.observe({"type": "ai_message", "delta": "!"})
    assert checkpoint.content == "new!"
    checkpoint.observe({"type": "steer_applied", "next_assistant_message_id": "m2"})
    assert checkpoint.content == "" and checkpoint.message_id == "m2"
