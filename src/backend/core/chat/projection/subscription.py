"""Native snapshot + tail subscription. Transport EOF carries no task verdict."""

import asyncio
import json
import time

import core.runs.clock as clock
from core.runs import control
from core.chat.projection.reducer import new_projection
from core.foundation.infra.concurrency.background import stop_task
from core.runs import constants as run_constants
from core.agent.interaction import store as interaction_store
from core.runs.events.store import sort_key, get_run_event_stream


def _continues(batch, offset):
    """Whether *batch* starts with the event right after offset *offset*.

    Offsets advance by one per appended event, so nothing can be missing
    between the two. Gaps (unused reservations, a failed append) and a log
    restarted by recovery (``run_started``) are not proof and get checked.
    """
    if not batch or not offset:
        return False
    first = batch[0][1]
    return first.get("event_offset") == offset + 1 and first.get("type") != "run_started"


async def _snapshot_frame(state, run):
    """The projection as a page installs it.

    Confirmation decisions belong to the existing interaction store,
    not the event log. Never resurrect a gate that has been decided.
    """
    signals = dict(state["signals"])
    for key, signal in list(signals.items()):
        if signal.get("type") not in {"file_confirm", "design_pick"}:
            continue
        record = await interaction_store.read("confirm", run.chat_id, signal.get("confirm_id"))
        if (
            record is None
            or record.get("decision")
            or record["expires_at"] <= time.time()
            or record["lease_until"] <= time.time()
        ):
            signals.pop(key)
    state = {**state, "signals": signals}
    return {"type": "run_snapshot", "state": state, "event_offset": state["event_offset"]}


async def _first_snapshot(stream, run_id):
    """(run, its projection, the log cursor the projection reaches)."""
    state, cursor = await stream.capture(run_id)
    run = await asyncio.to_thread(control.get_run, run_id)
    if run is None:
        raise RuntimeError("run no longer exists")
    if state is None and cursor == run_constants.EVENT_CURSOR_START and not run.last_event_offset:
        # Admission already owns an empty assistant row, before event 1.
        # This is the empty event prefix, not a reconstructed history row.
        state = new_projection(run_id)
        state["message_id"] = run.message_id
        state["started_at"] = clock.epoch_ms(run.started_at)
    if state is None or not state.get("message_id"):
        raise RuntimeError("run projection unavailable")
    if run.status in run_constants.TERMINAL_STATUSES:
        state, cursor = await _recapture(stream, run_id)
        state["terminal"] = True
    return run, state, cursor


async def _recapture(stream, run_id):
    state, cursor = await stream.capture(run_id)
    if state is None:
        raise RuntimeError("run projection expired")
    return state, cursor


async def _was_trimmed(stream, run_id, cursor):
    """Whether the log now starts after *cursor*: trimmed (MAXLEN), or cleared for a recovery."""
    first = await stream.read(run_id, limit=1)
    return bool(first) and sort_key(first[0][0]) > sort_key(cursor)


async def _frames(run_id):
    """A snapshot, then the events after it; another snapshot when the log lost some."""
    stream = get_run_event_stream()
    run, state, cursor = await _first_snapshot(stream, run_id)
    yield await _snapshot_frame(state, run)
    if state["terminal"]:
        return
    offset = state["event_offset"]
    while True:
        batch = await stream.wait(run_id, after=cursor, limit=100, timeout_ms=5000)
        if not batch:
            run = await asyncio.to_thread(control.get_run, run_id)
            if run and run.status in run_constants.TERMINAL_STATUSES:
                state, _ = await stream.capture(run_id)
                if state is not None:
                    state["terminal"] = True
                    yield await _snapshot_frame(state, run)
                return
        if (
            cursor != run_constants.EVENT_CURSOR_START
            and not _continues(batch, offset)
            and await _was_trimmed(stream, run_id, cursor)
        ):
            state, cursor = await _recapture(stream, run_id)
            offset = state["event_offset"]
            yield await _snapshot_frame(state, run)
            if state["terminal"]:
                return
            continue
        for cursor, event in batch:
            offset = event.get("event_offset")
            if event.get("type") == run_constants.TERMINAL_TYPE:
                yield {"type": "run_terminal", "event_offset": event["event_offset"]}
                return
            if event.get("type") != "model_progress":
                yield {k: v for k, v in event.items() if not k.startswith("_")}


async def _pump(run_id, queue):
    """Feed the frames to *queue*: an exception ends them with itself, a normal end with None."""
    try:
        async for event in _frames(run_id):
            await queue.put(event)
    except Exception as exc:
        await queue.put(exc)
    else:
        await queue.put(None)


async def subscribe_run(run_id):
    """The run as server-sent events, with a heartbeat while nothing happens."""
    queue = asyncio.Queue(maxsize=64)
    task = asyncio.create_task(_pump(run_id, queue), name=f"run_subscription:{run_id}")
    try:
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), timeout=15)
            except asyncio.TimeoutError:
                yield ": heartbeat\n\n"
                continue
            if isinstance(event, Exception):
                raise event
            if event is None:
                await task
                return
            yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
    finally:
        await stop_task(task)
