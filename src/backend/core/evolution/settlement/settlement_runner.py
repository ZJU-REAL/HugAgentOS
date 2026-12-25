"""Join the two background tasks a turn produces into one settlement.

* **evidence assembly** runs right after the stream closes and is fast;
* **the memory write pipeline** calls the LLM and finishes seconds later, and is the
  only component that knows how many memories were actually written (the retrieval
  count is what the turn *read*, never a substitute).

Whoever arrives last triggers settlement; a watchdog settles anyway if the memory
pipeline never reports, so a turn is never left pending forever.
"""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# How long to wait for the memory pipeline before settling without it. Extractors
# call an LLM with their own 30s timeout, so this sits just beyond that: settling
# early would report zero writes for a turn that was about to write.
MEMORY_WAIT_SECONDS = 45.0


@dataclass
class _PendingTurn:
    message_id: str
    episode_id: str = ""
    # Set once evidence assembly has registered; until then a memory report has
    # nowhere to land and is parked.
    registered: bool = False
    expects_memory: bool = False
    memory_reported: bool = False
    memory_entries: List[Dict[str, Any]] = field(default_factory=list)
    memory_failed: bool = False
    timer: Optional[threading.Timer] = None


# Turns already settled. A report arriving after the watchdog fired must not settle
# again: it would overwrite a good summary with an empty one. Bounded, because this
# is process-lifetime state on a hot path.
_settled: "OrderedDict[str, None]" = OrderedDict()
_SETTLED_MEMORY = 512


def _remember_settled(message_id: str) -> None:
    _settled[message_id] = None
    while len(_settled) > _SETTLED_MEMORY:
        _settled.popitem(last=False)


def _entry(message_id: str) -> _PendingTurn:
    entry = process_state().pending.get(message_id)
    if entry is None:
        entry = _PendingTurn(message_id=message_id)
        process_state().pending[message_id] = entry
    return entry


def _start_watchdog(entry: _PendingTurn) -> None:
    """Settle without the missing party after ``MEMORY_WAIT_SECONDS``. Caller holds the lock."""
    if entry.timer is None:
        entry.timer = threading.Timer(
            MEMORY_WAIT_SECONDS, lambda: _settle(entry.message_id, timed_out=True)
        )
        entry.timer.daemon = True
        entry.timer.start()


def register_turn(
    *,
    message_id: str,
    episode_id: str = "",
    expects_memory: bool = False,
) -> None:
    """Evidence assembly finished; settle now, or wait for the memory pipeline."""
    if not message_id:
        return

    with process_state().lock:
        if message_id in _settled:
            return
        entry = _entry(message_id)
        entry.episode_id = episode_id or entry.episode_id
        entry.expects_memory = expects_memory
        entry.registered = True
        ready = entry.memory_reported or not expects_memory
        if not ready:
            _start_watchdog(entry)

    if ready:
        _settle(message_id)


def report_memory_writes(
    message_id: str,
    *,
    items: Optional[List[Dict[str, Any]]] = None,
    failed: bool = False,
) -> None:
    """The write pipeline reporting the memories it actually persisted.

    Called on every exit path — including the gates that skip writing entirely —
    so a turn is never left waiting on a report that will not come.
    """
    if not message_id:
        return

    with process_state().lock:
        if message_id in _settled:
            return
        entry = _entry(message_id)
        entry.memory_reported = True
        entry.memory_entries = list(items or [])
        entry.memory_failed = bool(failed)
        ready = entry.registered
        if not ready:
            # If evidence assembly failed it never registers: settle on the memory
            # facts alone rather than leak this entry.
            _start_watchdog(entry)

    if ready:
        _settle(message_id)


def acknowledge_durable_settlement(message_id: str) -> None:
    """Retire the in-process watchdog before the Outbox settles durably.

    The Outbox writes the authoritative card, so the timer must not race in
    afterwards and replace it with a provisional timeout result. A crash after this
    is safe: the Outbox row stays retryable without this process-local state.
    """
    if not message_id:
        return
    with process_state().lock:
        entry = process_state().pending.pop(message_id, None)
        if entry is not None and entry.timer is not None:
            entry.timer.cancel()
        _remember_settled(message_id)


def _settle(message_id: str, *, timed_out: bool = False) -> None:
    """Build the summary and persist it. Never raises — this runs post-response."""
    with process_state().lock:
        entry = process_state().pending.pop(message_id, None)
        if entry is None or message_id in _settled:
            return  # already settled
        if entry.timer is not None:
            entry.timer.cancel()
        _remember_settled(message_id)

    if timed_out and entry.expects_memory:
        # Not an error: the pipeline may still be running.
        logger.debug(
            "[evolution] settling %s without a memory report (waited %.0fs)",
            message_id,
            MEMORY_WAIT_SECONDS,
        )

    try:
        from core.evolution.settlement.settlement import settle_turn
        from core.evolution.settlement.settlement_store import persist_summary

        summary = settle_turn(
            message_id=message_id,
            episode_id=entry.episode_id,
            memory_entries=entry.memory_entries,
            memory_failed=entry.memory_failed,
            memory_enabled=entry.expects_memory,
        )
        persist_summary(message_id, summary)
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("[evolution] settling %s failed: %s", message_id, exc)


def reset_for_tests() -> None:
    with process_state().lock:
        for entry in process_state().pending.values():
            if entry.timer is not None:
                entry.timer.cancel()
        process_state().pending.clear()
        _settled.clear()


@dataclass
class SettlementRunnerState:
    lock: object = field(default_factory=threading.Lock)
    pending: Dict[str, _PendingTurn] = field(default_factory=dict)


_STATE = SettlementRunnerState()


def process_state() -> SettlementRunnerState:
    return _STATE
