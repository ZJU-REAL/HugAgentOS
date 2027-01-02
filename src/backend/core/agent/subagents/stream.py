"""Relay call_subagent's internal thinking / tool_call / tool_result / content events
into the main chat SSE stream in real time.

A sub-agent runs in its own empty ContextVar context, so it cannot reach the parent
run's stream state. ``stream()`` attaches its ``event_q`` and loop here; ``call_subagent``
and background job notifications deliver to it through ``push``.

Keyed by chat_id: a chat has only one active run at a time (chat_run serialization).
Without a chat_id the key is ``_nochat_``, where a rare collision is acceptable. State is
in-process: a sub-agent always runs in its parent run's process.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from dataclasses import dataclass, field
from typing import Any, Dict, Optional
from core.agent.constants import SUBAGENT_QUEUE_KIND

logger = logging.getLogger(__name__)

_NO_CHAT = "_nochat_"


@dataclass
class _Bus:
    loop: asyncio.AbstractEventLoop
    queue: asyncio.Queue


def _key(chat_id: Optional[str]) -> str:
    return str(chat_id) if chat_id else _NO_CHAT


def attach(chat_id: Optional[str], loop: asyncio.AbstractEventLoop, queue: asyncio.Queue) -> None:
    """Register this run's event outlet (event_q + its loop) when stream() starts."""
    with process_state().LOCK:
        process_state().BUSES[_key(chat_id)] = _Bus(loop=loop, queue=queue)


def detach(chat_id: Optional[str]) -> None:
    """Deregister when stream() winds down — prevents late events from writing to a finished run's event_q."""
    with process_state().LOCK:
        process_state().BUSES.pop(_key(chat_id), None)


def push(chat_id: Optional[str], payload: Dict[str, Any]) -> None:
    """Deliver one sub-agent event to the chat's main stream queue, from any thread.

    Discarded when the chat has no active stream or its loop is closed; never raises.
    """
    with process_state().LOCK:
        bus = process_state().BUSES.get(_key(chat_id))
    if bus is None:
        return
    try:
        bus.loop.call_soon_threadsafe(bus.queue.put_nowait, (SUBAGENT_QUEUE_KIND, payload))
    except RuntimeError:
        # Loop already closed (run wind-down race) — just discard.
        pass
    except Exception:  # noqa: BLE001 — a side-channel failure must never affect the sub-agent's main flow
        logger.debug("[subagent-stream] push failed (ignored)", exc_info=True)


def is_active(chat_id: Optional[str]) -> bool:
    """Whether the chat currently has an active stream listening — lets call_subagent decide whether to emit streaming events."""
    with process_state().LOCK:
        return _key(chat_id) in process_state().BUSES


@dataclass
class StreamState:
    LOCK: threading.RLock = field(default_factory=threading.RLock)
    BUSES: Dict[str, _Bus] = field(default_factory=dict)


_STATE = StreamState()


def process_state() -> StreamState:
    return _STATE
