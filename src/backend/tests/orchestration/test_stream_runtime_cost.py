"""A follower probes the log head only when needed; a failed write is followed by a whole one."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

import core.chat.projection.subscription as subscription
import core.chat.worker.reply.chunks as chunks
import core.chat.worker.reply.inflight_draft as inflight_draft
import core.chat.worker.reply.saving as snapshots
from core.runs import constants as run_constants

import core.chat.worker.inactivity as inactivity
from tests.orchestration.test_inflight_persistence_cost import _turn


# --- stream_loop -------------------------------------------------------------


# --- watchdog ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_watchdog_still_fails_a_silent_workflow():
    closed = []

    async def workflow():
        try:
            yield {"type": "content", "delta": "a"}
            await asyncio.sleep(10)
            yield {"type": "content", "delta": "b"}
        finally:
            closed.append(True)

    with pytest.raises(TimeoutError):
        async for _ in inactivity.with_inactivity_timeout(workflow(), 0.05):
            pass
    assert closed == [True]


# --- subscription ------------------------------------------------------------


def _event(offset, kind="content"):
    return (f"{1000 + offset}-0", {"type": kind, "event_offset": offset, "delta": str(offset)})


class _Stream:
    """A run log whose follower reads are scripted batch by batch."""

    def __init__(self, batches, head):
        self.batches = list(batches)
        self.head = head
        self.head_reads = 0
        self.captures = 0

    async def capture(self, run_id):
        self.captures += 1
        if self.captures == 1:
            return {"message_id": "m", "event_offset": 1, "signals": {}, "terminal": False}, "1001-0"
        return {"message_id": "m", "event_offset": 50, "signals": {}, "terminal": True}, "1050-0"

    async def wait(self, run_id, *, after, limit, timeout_ms):
        return self.batches.pop(0)

    async def read(self, run_id, *, after=run_constants.EVENT_CURSOR_START, limit=None):
        self.head_reads += 1
        return [self.head]


async def _follow(monkeypatch, stream):
    run = SimpleNamespace(chat_id="c", status="running", last_event_offset=1, message_id="m")
    monkeypatch.setattr(subscription, "get_run_event_stream", lambda: stream)
    monkeypatch.setattr(subscription.control, "get_run", lambda run_id: run)
    frames = []
    async for frame in subscription.subscribe_run("r"):
        frames.append(frame)
    return frames


@pytest.mark.asyncio
async def test_a_gap_after_trimming_still_restarts_from_a_snapshot(monkeypatch):
    # Events 2..9 were trimmed (MAXLEN): the batch starts at 10 and so does the log.
    stream = _Stream([[_event(10), _event(11)]], head=_event(10))
    frames = await _follow(monkeypatch, stream)
    assert stream.head_reads == 1
    assert stream.captures == 2
    assert sum('"run_snapshot"' in f for f in frames) == 2


@pytest.mark.asyncio
async def test_a_log_restarted_by_recovery_is_checked_even_when_offsets_line_up(monkeypatch):
    stream = _Stream([[_event(2, kind="run_started")]], head=_event(2, kind="run_started"))
    await _follow(monkeypatch, stream)
    assert stream.head_reads == 1


# --- tool error classification ----------------------------------------------


# --- in-flight writes --------------------------------------------------------


@pytest.mark.asyncio
async def test_a_write_landing_after_a_failed_one_sets_every_column(monkeypatch):
    landed = []

    def write_row(run_id, owner, write):
        if write.event_offset == 2:  # the second write below fails
            raise RuntimeError("db down")
        landed.append(write)
        return True

    monkeypatch.setattr(inflight_draft, "write_row", write_row)
    turn = _turn()
    await chunks.consume_chunk(turn, {"type": "content", "delta": "one "})
    await snapshots.flush_pending(turn)  # lands whole: the draft knows the row

    await chunks.consume_chunk(turn, {"type": "content", "delta": "two "})
    first = await snapshots._capture(turn)  # text only
    await chunks.consume_chunk(
        turn,
        {"type": "model_step", "step": {"schema": 1, "kind": "assistant", "blocks": [{"type": "text", "text": "x"}]}},
    )
    turn.offsets.last += 1
    second = await snapshots._capture(turn)  # steps only, captured before the first fails
    assert first.groups == frozenset({"text"}) and second.groups == frozenset({"steps"})

    assert await snapshots._land(turn, first) is False
    assert await snapshots._land(turn, second) is True
    # What the row holds after the failure is unknown: nothing is patched against it.
    write = landed[-1]
    assert write.groups == frozenset({"text", "cards", "steps"})
    assert write.content_keep is None and write.stored_content == "one two "
    assert write.steps_keep is None and write.model_steps == write.stored_steps
