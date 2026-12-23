"""Cycle metrics: skill reuse, memory coverage, orchestration efficiency and
human-intervention rate, as rolling series.

**No back-filling.** A period without enough data is reported as missing; an invented
curve is worse than a gap because it is believed. The console reads this module
directly; computing these series elsewhere would let two numbers drift apart.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from core.evolution.constants import EV_MEMORY_RETRIEVED, EV_SKILL_SELECTED

logger = logging.getLogger(__name__)

CYCLE_DAYS = 7
MIN_EPISODES_PER_CYCLE = 5


def _rate(part: int, whole: int) -> Optional[float]:
    return round(part / whole, 4) if whole else None


def _cycle_bounds(index: int):
    end = datetime.now(timezone.utc) - timedelta(days=CYCLE_DAYS * index)
    return end - timedelta(days=CYCLE_DAYS), end


def compute_cycle(db, *, index: int) -> Optional[Dict[str, Any]]:
    """Metrics for one cycle, or ``None`` when there is too little data.

    Not zeros: zero is a measurement, "we do not know" is not.
    """
    from core.db.models.evolution import EvolutionCandidate, EvolutionEpisode, EvolutionTraceEvent

    start, end = _cycle_bounds(index)
    episodes = (
        db.query(EvolutionEpisode)
        .filter(
            EvolutionEpisode.created_at >= start,
            EvolutionEpisode.created_at < end,
        )
        .all()
    )
    if len(episodes) < MIN_EPISODES_PER_CYCLE:
        return None

    episode_ids = [e.episode_id for e in episodes]
    events = (
        db.query(EvolutionTraceEvent)
        .filter(EvolutionTraceEvent.episode_id.in_(episode_ids))
        .all()
    )

    skill_selected = 0
    skill_considered = 0
    memory_hits = 0
    for event in events:
        payload = event.payload or {}
        if event.event_type == EV_SKILL_SELECTED:
            selected = payload.get("selected") or []
            rejected = payload.get("rejected") or []
            skill_selected += len(selected)
            skill_considered += len(selected) + len(rejected)
        elif event.event_type == EV_MEMORY_RETRIEVED:
            memory_hits += int(payload.get("injected") or 0)

    graded = [e for e in episodes if e.quality_score is not None]
    succeeded = [e for e in graded if e.quality_score >= 0.65]

    candidates = (
        db.query(EvolutionCandidate)
        .filter(
            EvolutionCandidate.created_at >= start,
            EvolutionCandidate.created_at < end,
        )
        .all()
    )
    manual = [c for c in candidates if c.approved_by]

    return {
        "cycle": index,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "episodes": len(episodes),
        "skill_reuse_rate": _rate(skill_selected, skill_considered),
        "memory_coverage": _rate(memory_hits, len(episodes)),
        "orchestration_efficiency": _rate(len(succeeded), len(graded)),
        "human_intervention_rate": _rate(len(manual), len(candidates)),
    }


def recent_cycles(db, *, limit: int = 12) -> List[Dict[str, Any]]:
    """Most recent cycles that actually have data, oldest first.

    Cycles without enough data are omitted rather than emitted as zeros — the
    client renders "collecting data" for the gap.
    """
    out: List[Dict[str, Any]] = []
    for index in range(limit):
        try:
            cycle = compute_cycle(db, index=index)
        except Exception as exc:
            logger.debug("[metrics] cycle %d failed: %s", index, exc)
            continue
        if cycle is not None:
            out.append(cycle)
    return out[::-1]
