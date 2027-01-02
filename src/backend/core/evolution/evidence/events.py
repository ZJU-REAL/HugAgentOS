"""Trace events for the evolution evidence plane.

One causal view of a task, including what no other table records: which memories
were injected and which skills were considered but not selected. The response path
only binds versions and appends events; assembly, joining and attribution happen
after the stream closes.
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.foundation.db.engine import SessionLocal
from core.foundation.db.models.evolution import EvolutionTraceEvent

logger = logging.getLogger(__name__)

ACTOR_SYSTEM = "system"

# Larger payloads are result bodies that already live in their own table; they are
# replaced by a reference so the event table stays queryable.
_MAX_INLINE_PAYLOAD_CHARS = 4000


@dataclass
class TraceEvent:
    """One append-only observation about a run."""

    event_type: str
    # Join key: assistant message ids are already present on every log table.
    message_id: str = ""
    run_id: str = ""
    chat_id: str = ""
    user_id: str = ""
    seq: int = 0
    actor_type: str = ACTOR_SYSTEM
    actor_id: str = ""
    asset_kind: str = ""
    payload: Dict[str, Any] = field(default_factory=dict)
    payload_ref: str = ""
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    event_id: str = field(default_factory=lambda: f"ev_{uuid.uuid4().hex[:20]}")


def _shrink(payload: Dict[str, Any]) -> tuple[Dict[str, Any], str]:
    """Keep events small; hand back a reference when the payload is a body."""
    try:
        encoded = json.dumps(payload, ensure_ascii=False, default=str)
    except Exception:
        return {"_unserializable": True}, ""
    if len(encoded) <= _MAX_INLINE_PAYLOAD_CHARS:
        return payload, ""
    ref = f"oversized:{len(encoded)}"
    return {"_truncated": True, "_bytes": len(encoded)}, ref


def split_stored(db, message_id: str, events: Sequence[TraceEvent]) -> Tuple[int, List[TraceEvent]]:
    """How many events the run already has stored, and which of ``events`` are not among them
    (by ``seq``): repeating a write is a no-op."""
    rows = db.query(EvolutionTraceEvent.seq).filter(EvolutionTraceEvent.message_id == message_id)
    stored = {seq for (seq,) in rows}
    return len(stored), [event for event in events if event.seq not in stored]


def event_rows(
    events: Sequence[TraceEvent], *, episode_id: Optional[str] = None
) -> List[EvolutionTraceEvent]:
    return [EvolutionTraceEvent(**vars(event), episode_id=episode_id) for event in events]


def persist_events(events: Sequence[TraceEvent]) -> int:
    """Store one run's events outside an episode; returns how many were new. Never raises."""
    if not events:
        return 0
    try:
        with SessionLocal() as db:
            _stored, new = split_stored(db, events[0].message_id, events)
            db.add_all(event_rows(new))
            db.commit()
            return len(new)
    except Exception as exc:
        logger.warning("[trace-store] persist failed (%d events): %s", len(events), exc)
        return 0


class TraceSink:
    """Collects a run's events, then flushes them in one write.

    Buffering keeps per-event database round-trips off the response path and makes
    ``seq`` correct without a shared counter. A flush failure is logged and
    swallowed: evidence never costs the user their answer.
    """

    def __init__(
        self,
        *,
        run_id: str = "",
        message_id: str = "",
        chat_id: str = "",
        user_id: str = "",
    ) -> None:
        self.run_id = run_id
        self.message_id = message_id
        self.chat_id = chat_id
        self.user_id = user_id
        self._events: List[TraceEvent] = []
        self._seq = 0
        self._flushed = False

    @property
    def events(self) -> List[TraceEvent]:
        return list(self._events)

    def append(
        self,
        event_type: str,
        payload: Optional[Dict[str, Any]] = None,
        *,
        actor_type: str = ACTOR_SYSTEM,
        actor_id: str = "",
        asset_kind: str = "",
    ) -> Optional[TraceEvent]:
        """Record one observation. Never raises."""
        try:
            body, ref = _shrink(dict(payload or {}))
            self._seq += 1
            event = TraceEvent(
                event_type=event_type,
                message_id=self.message_id,
                run_id=self.run_id,
                chat_id=self.chat_id,
                user_id=self.user_id,
                seq=self._seq,
                actor_type=actor_type,
                actor_id=actor_id,
                asset_kind=asset_kind,
                payload=body,
                payload_ref=ref,
            )
            self._events.append(event)
            return event
        except Exception as exc:  # pragma: no cover - defensive
            logger.debug("[trace] append failed, dropping event: %s", exc)
            return None

    def flush(self) -> int:
        """Persist buffered events. Idempotent; safe to call more than once."""
        if self._flushed or not self._events:
            return 0
        written = persist_events(self._events)
        self._flushed = written > 0
        return written
