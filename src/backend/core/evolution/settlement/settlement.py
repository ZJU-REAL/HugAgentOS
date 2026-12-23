"""Per-turn evolution settlement: what did this turn teach the system?

The card reports memory writes and nothing else. Skills and orchestration are mined
in batch, so no single turn creates one, and opening an installed skill is not an
evolution. It carries the entries themselves (text plus an edit/delete handle), not
a count, so the user can check and correct them.

Memory is written after the stream closes, so the closing frame carries only a
marker; ``settlement_runner`` settles in the background and the result is stored on
the message for reloads and disconnected clients.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from core.evolution.constants import SETTLE_EMPTY, SETTLE_PENDING, SETTLE_SETTLED

# Status vocabulary: single source of truth, the client only maps it to text.
ST_WRITTEN = "written"
ST_FAILED = "failed"


@dataclass
class MemoryEntry:
    """One memory written this turn, as shown on the card.

    ``handle`` is what makes the entry actionable: a profile field key for L1,
    a mem0 id for L2, or a Neo4j relation id for L3. An entry without one cannot
    be corrected or deleted, so it is never emitted.
    """

    layer: str
    handle: str
    text: str
    kind: str = ""
    why: str = ""
    applies_to: str = ""
    action: str = "write"

    def is_valid(self) -> bool:
        return bool(self.handle and self.text and self.layer)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "layer": self.layer,
            "handle": self.handle,
            "text": self.text,
            "kind": self.kind,
            "why": self.why,
            "applies_to": self.applies_to,
            "action": self.action,
        }

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "MemoryEntry":
        return cls(
            layer=str(raw.get("layer") or ""),
            handle=str(raw.get("handle") or ""),
            text=str(raw.get("text") or ""),
            kind=str(raw.get("kind") or ""),
            why=str(raw.get("why") or ""),
            applies_to=str(raw.get("applies_to") or ""),
            action=str(raw.get("action") or "write"),
        )


@dataclass
class EvolutionSummary:
    """What the card and the side panel render for one turn."""

    episode_id: str = ""
    message_id: str = ""
    state: str = SETTLE_PENDING
    status: str = ""
    entries: List[MemoryEntry] = field(default_factory=list)
    error: str = ""
    settled_at: str = ""

    @property
    def gain(self) -> int:
        """Capability delta headline — one per memory actually written."""
        return len(self.entries)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "episode_id": self.episode_id,
            "message_id": self.message_id,
            "state": self.state,
            "status": self.status,
            "gain": self.gain,
            "entries": [e.to_dict() for e in self.entries],
            "error": self.error,
            "settled_at": self.settled_at,
        }


def pending_payload(*, message_id: str) -> Dict[str, Any]:
    """The marker carried on the closing frame, so the client knows what to watch.

    It renders nothing: the card appears only once settlement has something to show.
    """
    return {"message_id": message_id, "state": SETTLE_PENDING}


def settle_turn(
    *,
    message_id: str,
    episode_id: str = "",
    memory_entries: Optional[List[Dict[str, Any]]] = None,
    memory_failed: bool = False,
    memory_enabled: bool = True,
) -> EvolutionSummary:
    """Turn the memory pipeline's report into the card payload.

    ``state`` is ``empty`` when nothing was written — the overwhelmingly common
    case — and the client then renders no card at all.
    """
    summary = EvolutionSummary(
        episode_id=episode_id,
        message_id=message_id,
        state=SETTLE_SETTLED,
        settled_at=datetime.now(timezone.utc).isoformat(),
    )
    if memory_failed:
        summary.status = ST_FAILED
        return summary

    if memory_enabled:
        entries = [MemoryEntry.from_dict(raw) for raw in memory_entries or []]
        summary.entries = [entry for entry in entries if entry.is_valid()]
    if summary.entries:
        summary.status = ST_WRITTEN
    else:
        summary.state = SETTLE_EMPTY
    return summary
