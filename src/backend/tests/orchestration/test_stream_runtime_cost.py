"""Per-token and per-batch costs of the run stream, pinned by call counts.

* a raw token reaches the coalescer without an async generator or a task
  (``stream_loop`` maps deltas through ``feed_delta``, waits without ``wait_for``);
* the inactivity watchdog steps the workflow without a task per chunk;
* a follower probes the log head only when its batch may have skipped events;
* the tool-error classification answers exactly as the full scan it replaces;
* an in-flight write captured before an earlier write failed still sets every column.
"""

from __future__ import annotations

import asyncio
import re
import sys
from types import SimpleNamespace

import pytest

import core.chat.projection.subscription as subscription
import core.chat.runtime.chunks as chunks
import core.chat.runtime.inflight_draft as inflight_draft
import core.chat.runtime.snapshots as snapshots
import core.runs.watchdog as watchdog
from core.chat.runtime.turn_state import TurnState
from core.chat.tool_log import SegmentRecorder
from core.llm.runtime.stream_text import looks_like_tool_error
from core.llm.runtime.streaming import StreamingAgent
from core.runs import constants as run_constants


@pytest.fixture
def wait_for_callers(monkeypatch):
    """Modules that called ``asyncio.wait_for`` (a task per call on py3.11)."""
    callers = []
    real = asyncio.wait_for

    def counting(*args, **kwargs):
        callers.append(sys._getframe(1).f_globals.get("__name__"))
        return real(*args, **kwargs)

    monkeypatch.setattr(asyncio, "wait_for", counting)
    return callers


# --- stream_loop -------------------------------------------------------------


class TextBlockDeltaEvent:  # noqa: D101 - name-dispatched
    def __init__(self, delta):
        self.delta = delta


class ToolCallStartEvent:  # noqa: D101
    def __init__(self, tid="t1", name="bash"):
        self.tool_call_id = tid
        self.tool_call_name = name


def _fake_agent(events):
    async def reply_stream(inputs=None):
        for ev in events:
            yield ev

    state = SimpleNamespace(
        user_id="u1",
        chat_id="c1",
        apply_request_context=lambda ctx, text: None,
        context=SimpleNamespace(extend=lambda msgs: None),
        pending_mcp_progress=[],
    )
    return SimpleNamespace(state=state, model=None, reply_stream=reply_stream)


@pytest.mark.asyncio
async def test_raw_tokens_bypass_the_event_generator_and_wait_for(monkeypatch, wait_for_callers):
    mapped_through_generator = []
    real_map_event = StreamingAgent._map_event

    def counting_map_event(self, ev, **kwargs):
        mapped_through_generator.append(type(ev).__name__)
        return real_map_event(self, ev, **kwargs)

    monkeypatch.setattr(StreamingAgent, "_map_event", counting_map_event)
    tokens = [TextBlockDeltaEvent(f"w{i} ") for i in range(50)]
    agent = StreamingAgent(_fake_agent([ToolCallStartEvent(), *tokens]), mcp_clients=[])
    out = [item async for item in agent.stream(session_messages=[], context={})]

    assert mapped_through_generator == ["ToolCallStartEvent"]
    assert out[0] == ("tool_call_start", {"name": "bash", "id": "t1"})
    text = "".join(payload for kind, payload in out if kind == "text_delta")
    assert text == "".join(f"w{i} " for i in range(50))
    assert "core.llm.runtime.stream_loop" not in wait_for_callers


# --- watchdog ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_watchdog_steps_the_workflow_without_a_task_per_chunk(wait_for_callers):
    stepped_in = []

    async def workflow():
        for i in range(20):
            stepped_in.append(asyncio.current_task())
            yield {"type": "content", "delta": str(i)}

    consumer = asyncio.current_task()
    items = [item async for item in watchdog._aiter_with_inactivity_timeout(workflow(), 5)]
    assert [item["delta"] for item in items] == [str(i) for i in range(20)]
    assert set(stepped_in) == {consumer}
    assert wait_for_callers == []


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
        async for _ in watchdog._aiter_with_inactivity_timeout(workflow(), 0.05):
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
    monkeypatch.setattr(subscription.runtime, "get_run", lambda run_id: run)
    frames = []
    async for frame in subscription.subscribe_run("r"):
        frames.append(frame)
    return frames


@pytest.mark.asyncio
async def test_a_contiguous_batch_is_followed_without_probing_the_log_head(monkeypatch):
    stream = _Stream(
        [[_event(2), _event(3)], [_event(4), ("1005-0", {"type": "__terminal__", "event_offset": 5})]],
        head=_event(2),
    )
    frames = await _follow(monkeypatch, stream)
    assert stream.head_reads == 0
    assert [f for f in frames if '"content"' in f] and frames[-1].startswith("data:")
    assert '"run_terminal"' in frames[-1]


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


def test_continuity_needs_the_next_offset():
    assert subscription._continues([_event(5)], 4)
    assert not subscription._continues([_event(6)], 4)  # gap: unused reservation or trimmed
    assert not subscription._continues([], 4)
    assert not subscription._continues([_event(1)], 0)


# --- tool error classification ----------------------------------------------

_HTTP = re.compile(r"HTTP\s*[45]\d\d")


def _reference(content):
    """The classification before the anchored scan, for equivalence."""
    if not content:
        return False
    s = content.strip()
    if not s:
        return False
    head = s[:64]
    if s.startswith(('{"error"', "{'error'", '{"ok": false', '{"ok":false')):
        return True
    if '"ok": false' in head or '"ok":false' in head:
        return True
    if s.startswith(("Error executing tool", "Error: ", "Traceback (most recent call last)")):
        return True
    if "validation error for" in head:
        return True
    if "不存在或已删除" in s or "无权访问" in head:
        return True
    return bool(_HTTP.search(s))


@pytest.mark.parametrize(
    "content",
    [
        "",
        "   ",
        "ok",
        '{"error": "x"}',
        "x" * 10_000 + "HTTP 404",
        "x" * 10_000 + "HTTP  503 tail",
        "HTTP/1.1 200 OK then later HTTP 500",
        "HTTPS 404",
        "HTTP 200 only",
        "HTTP\n\t502",
        "HTTP 4x",
        "http 404",
        "数据" * 5000 + "HTTP 401",
        "tail says 不存在或已删除",
        "Error: boom",
    ],
)
def test_tool_error_classification_matches_the_full_scan(content):
    assert looks_like_tool_error(content) is _reference(content)


def test_the_error_regex_only_matches_at_its_literal_prefix():
    """looks_like_tool_error scans for HTTP_ERR_PREFIX before running the regex:
    a regex that could match without that exact, case-sensitive prefix breaks it."""
    from core.llm import constants as llm_constants

    pattern = llm_constants.HTTP_ERR_RE
    assert pattern.pattern.startswith(re.escape(llm_constants.HTTP_ERR_PREFIX))
    assert not pattern.flags & re.IGNORECASE


# --- in-flight writes --------------------------------------------------------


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

    async def emit(event, terminal=False):
        turn.offsets.last += 1

    turn.emit = emit
    return turn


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
    await snapshots._flush_pending(turn)  # lands whole: the draft knows the row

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
