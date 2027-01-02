"""Replay and follow durable run events from the requested offset."""

from __future__ import annotations

import asyncio
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple

from core.runs import control
from core.runs import constants as run_constants
import redis.exceptions as _redis_exceptions
from core.foundation.db.threads import run_db
from core.foundation.infra.logging import get_logger
from core.runs.events.store import Entry, get_run_event_stream

logger = get_logger(__name__)

_REPLAY_PAGE = 200


def _drain(
    entries: Optional[List[Entry]], from_offset: int, cursor: str
) -> Tuple[List[Dict[str, Any]], str, bool]:
    """Split a batch into deliverable events, the new cursor, and "saw terminal".

    Skips ``model_progress`` markers: nothing writes them anymore (the reaper
    trusts in-process task liveness), but entries from older builds may survive
    within the log's TTL and must never reach clients — the frontend treats an
    unknown event type as "pending ended".

    An empty batch may arrive as ``None`` rather than ``[]``; a read that
    returns nothing must never surface to the client as "流式响应中断".
    """
    delivered: List[Dict[str, Any]] = []
    for entry_cursor, event in entries or ():
        cursor = entry_cursor
        if not isinstance(event, dict) or event.get("type") == "model_progress":
            continue
        if event.get("type") == run_constants.TERMINAL_TYPE:
            return delivered, cursor, True
        if event.get("_offset", 0) > from_offset:
            delivered.append(event)
    return delivered, cursor, False


async def follow_run(run_id: str, *, from_offset: int = 0) -> AsyncIterator[Dict[str, Any]]:
    """Read the run's event log, delivering events after ``from_offset``.

    Flow:
    1. Replay everything recorded so far; deliver those with ``_offset > from_offset``
    2. Block on the log waiting for new events
    3. Stop when a ``__terminal__``-typed event arrives
    4. Wait timed out + run in a terminal state → drain once more, then exit
       gracefully (backstop so the follower never hangs forever)

    Which log backs this — Redis Streams or the in-process one — is the
    deployment's choice; see :mod:`core.runs.events.store`.
    """
    events = get_run_event_stream()

    run = await run_db(control.get_run, run_id)
    if run is None:
        # The route layer has already authorized the run; this is a second line of defense
        raise control.ChatRunNotFound(f"chat run {run_id} not found")

    cursor = run_constants.EVENT_CURSOR_START

    # ── Phase 1: replay historical events ──
    history: List[Entry] = []
    read_to = cursor
    try:
        # In pages, so that decoding a long log does not hold the event loop, but all of it
        # before the first delivery: a slow reader must not lose entries to the log's trim.
        while page := await events.read(run_id, after=read_to, limit=_REPLAY_PAGE):
            history.extend(page)
            read_to = page[-1][0]
    except Exception as exc:
        logger.warning("chat_run_xrange_failed", run_id=run_id, error=str(exc), exc_info=exc)

    delivered, cursor, terminal_seen = _drain(history, from_offset, cursor)
    for event in delivered:
        yield event
    if terminal_seen:
        return

    # ── Phase 2: blocking tail ──
    while True:
        try:
            batch = await events.wait(
                run_id, after=cursor, limit=100, timeout_ms=run_constants.XREAD_BLOCK_MS
            )
        except _redis_exceptions.TimeoutError:
            # Benign: the block window elapsed with no new events — semantically
            # identical to an empty result. (redis-py 8.0 defaults socket_timeout
            # to 5s; if it ever equals XREAD_BLOCK_MS the read raises here on
            # every idle window instead of returning nil. We size socket_timeout
            # well above the block in core/foundation/infra/redis.py, but treat the timeout
            # as "no events" regardless so a long, quiet run never spams logs.)
            batch = []
        except Exception as exc:
            logger.warning("chat_run_xread_failed", run_id=run_id, error=str(exc), exc_info=exc)
            await asyncio.sleep(0.5)
            batch = []

        if not batch:
            # Nothing arrived: check whether the run reached a terminal state
            current = await run_db(control.get_run, run_id)
            if current is not None and current.status in run_constants.TERMINAL_STATUSES:
                # After the terminal state, read the latest events once more (covers the race)
                try:
                    tail = await events.read(run_id, after=cursor, limit=200)
                except Exception:
                    tail = []
                delivered, cursor, _terminal = _drain(tail, from_offset, cursor)
                for event in delivered:
                    yield event
                return
            continue

        delivered, cursor, terminal_seen = _drain(batch, from_offset, cursor)
        for event in delivered:
            yield event
        if terminal_seen:
            return
