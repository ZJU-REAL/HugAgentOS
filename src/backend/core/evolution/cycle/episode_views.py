"""Flatten episodes and their trace events into the views the engines read."""
from __future__ import annotations
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Dict, List, Optional, Sequence
from core.foundation.db.engine import SessionLocal
from core.foundation.db.models.evolution import EvolutionEpisode, EvolutionTraceEvent
from core.evolution.constants import EV_MEMORY_RETRIEVED, EV_SKILL_OPENED, EV_SKILL_SELECTED, EV_TOOL_CALLED, PRIVACY_PRIVATE
from core.foundation.infra.time import utc_now
from core.memory.constants import LAYER_FACT, LAYER_GRAPH
from core.memory.recall.ref_shadow import build_ref_id
import logging

logger = logging.getLogger(__name__)

# What a view reads. The asset bundle (tens of KB per episode) stays in the database.
_VIEW_COLUMNS = (
    EvolutionEpisode.episode_id, EvolutionEpisode.chat_id, EvolutionEpisode.user_id, EvolutionEpisode.tenant_id,
    EvolutionEpisode.task_type, EvolutionEpisode.objective_preview, EvolutionEpisode.objective_hash,
    EvolutionEpisode.backfilled, EvolutionEpisode.outcome, EvolutionEpisode.quality_score, EvolutionEpisode.created_at,
)


@dataclass
class _Signals:
    """What the events of one episode add up to."""

    user_id: str
    tools: List[str] = field(default_factory=list)
    error_count: int = 0
    skills: List[str] = field(default_factory=list)
    selection_degraded: bool = False
    skills_opened: List[Dict[str, Any]] = field(default_factory=list)
    memory_refs: List[str] = field(default_factory=list)
    graph_refs: List[str] = field(default_factory=list)
    graph_relations: List[Dict[str, Any]] = field(default_factory=list)

    def tool_called(self, payload: Dict[str, Any]) -> None:
        if name := payload.get("tool_name"):
            self.tools.append(str(name))
        if str(payload.get("status") or "") == "error":
            self.error_count += 1

    def skill_selected(self, payload: Dict[str, Any]) -> None:
        self.selection_degraded = self.selection_degraded or bool(payload.get("degraded"))
        self.skills.extend(str(s) for s in (payload.get("selected") or []))

    def skill_opened(self, payload: Dict[str, Any]) -> None:
        self.skills_opened.append(
            {
                "skill_id": str(payload.get("skill_id") or ""),
                "tools_after_open": [str(t) for t in (payload.get("tools_after_open") or [])],
            }
        )

    def memory_retrieved(self, payload: Dict[str, Any]) -> None:
        for item in payload.get("items") or []:
            if item.get("content_hash"):
                self.memory_refs.append(self._ref(item, str(item.get("layer") or LAYER_FACT)))
        # L3 is tracked separately from L2: a graph relation is declarative
        # context and must never enter the memory→skill compiler as a procedure.
        for relation in payload.get("graph") or []:
            if not relation.get("content_hash"):
                continue
            self.graph_refs.append(self._ref(relation, LAYER_GRAPH))
            # Kept for the evidence resolver: only relation_id resolves a
            # skill's graph evidence back to the exact Neo4j edge.
            self.graph_relations.append(
                {
                    "relation_id": str(relation.get("relation_id") or ""),
                    "content_hash": str(relation["content_hash"]),
                    "predicate": str(relation.get("predicate") or ""),
                    "confidence": relation.get("confidence") or 0.0,
                    "workspace_id": str(relation.get("workspace_id") or "default"),
                }
            )

    def _ref(self, item: Dict[str, Any], layer: str) -> str:
        return build_ref_id(
            layer=layer,
            user_id=self.user_id,
            workspace_id=str(item.get("workspace_id") or "default"),
            content_hash=str(item["content_hash"]),
        )


_READERS = {
    EV_TOOL_CALLED: _Signals.tool_called,
    EV_SKILL_SELECTED: _Signals.skill_selected,
    EV_SKILL_OPENED: _Signals.skill_opened,
    EV_MEMORY_RETRIEVED: _Signals.memory_retrieved,
}


def view_for(episode, events) -> Dict[str, Any]:
    """One Episode plus its events, flattened into what the engines read.

    ``memory_refs`` carries the **stable content ref** the overlay keys on, not the
    raw content hash: an op proposed against a hash could never be applied.

    ``skills_opened`` is what the model chose to read; ``skill_sequence`` is what it
    was offered. Every decrement decision depends on the difference.

    ``selection_degraded`` marks turns where ranking could not run and everything
    loaded; those are not selections.
    """
    signals = _Signals(user_id=episode.user_id or "")
    for event in events:
        if (read := _READERS.get(event.event_type)) is not None:
            read(signals, event.payload or {})

    outcome = episode.outcome or {}
    return {
        "episode_id": episode.episode_id,
        "chat_id": episode.chat_id or "",
        "user_id": signals.user_id,
        "tenant_id": episode.tenant_id or "default",
        "verdict": outcome.get("verdict")
        or ("success" if (episode.quality_score or 0) >= 0.65 else "unknown"),
        "tool_sequence": signals.tools,
        "skill_sequence": signals.skills,
        "skills_opened": signals.skills_opened,
        "selection_degraded": signals.selection_degraded,
        "memory_refs": signals.memory_refs,
        "graph_refs": signals.graph_refs,
        "graph_relations": signals.graph_relations,
        "task_type": episode.task_type or "chat",
        "backfilled": bool(episode.backfilled),
        # Repeated tool errors are the observable form of "this run was stuck",
        # which sub-agent derivation needs.
        "stalled": signals.error_count >= 3,
        # What the user asked, for intent clustering. Sanitised at write time, so
        # this is the preview rather than the raw text.
        "objective": episode.objective_preview or "",
        "objective_hash": episode.objective_hash or "",
        "attributed_to": str(outcome.get("attributed_to") or ""),
        # Places an episode before or after an activation (negative transfer).
        "created_at": episode.created_at,
    }


def episode_rows(db):
    """A query over episodes that reads only what their views need."""
    return db.query(*_VIEW_COLUMNS)


def views_for_episodes(db, episodes: Sequence[Any]) -> List[Dict[str, Any]]:
    """The view of each episode (rows of :func:`episode_rows`), joined to its trace events in emission order."""
    if not episodes:
        return []
    events = (
        db.query(EvolutionTraceEvent.episode_id, EvolutionTraceEvent.event_type, EvolutionTraceEvent.payload)
        .filter(EvolutionTraceEvent.episode_id.in_([e.episode_id for e in episodes]))
        .order_by(EvolutionTraceEvent.seq.asc())
        .all()
    )
    by_episode: Dict[str, List[Any]] = {}
    for event in events:
        by_episode.setdefault(event.episode_id, []).append(event)
    return [view_for(episode, by_episode.get(episode.episode_id, [])) for episode in episodes]


def load_episode_views(*, limit: int = 500, since_days: Optional[int] = None) -> List[Dict[str, Any]]:
    """Flatten Episodes plus their trace events into the shape pattern mining wants.

    Backfilled Episodes are included on purpose: they cannot be replayed, but they
    show what recurs.

    ``since_days`` keeps only Episodes created within that many days; ``None``
    (the evolution cycle's default) applies no time window.
    """
    try:
        with SessionLocal() as db:
            # The single enforcement point for per-user opt-out: episodes of users
            # who declined are still recorded for their own card and history, but
            # never feed cross-user mining.
            query = episode_rows(db).filter(EvolutionEpisode.privacy_class != PRIVACY_PRIVATE)
            if since_days is not None:
                query = query.filter(EvolutionEpisode.created_at >= utc_now() - timedelta(days=since_days))
            episodes = (
                query.order_by(EvolutionEpisode.created_at.desc())
                .limit(limit)
                .all()
            )
            return views_for_episodes(db, episodes)
    except Exception as exc:
        logger.warning("[evolution-loop] loading episodes failed: %s", exc)
        return []
