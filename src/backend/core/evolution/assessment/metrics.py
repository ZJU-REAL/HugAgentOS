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
from core.foundation.db.models.evolution import (
    EvolutionCandidate,
    EvolutionEpisode,
    EvolutionTraceEvent,
)
from sqlalchemy import case, func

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

    start, end = _cycle_bounds(index)

    def created_within(model):
        return (model.created_at >= start, model.created_at < end)

    score = EvolutionEpisode.quality_score
    episodes, graded, succeeded = (
        db.query(
            func.count(),
            func.count(score),
            func.count(case((score >= 0.65, 1))),
        )
        .filter(*created_within(EvolutionEpisode))
        .one()
    )
    if episodes < MIN_EPISODES_PER_CYCLE:
        return None

    skill_selected = 0
    skill_considered = 0
    memory_hits = 0
    for event_type, payload in (
        db.query(EvolutionTraceEvent.event_type, EvolutionTraceEvent.payload)
        .join(EvolutionEpisode, EvolutionEpisode.episode_id == EvolutionTraceEvent.episode_id)
        .filter(
            EvolutionTraceEvent.event_type.in_((EV_SKILL_SELECTED, EV_MEMORY_RETRIEVED)),
            *created_within(EvolutionEpisode),
        )
    ):
        payload = payload or {}
        if event_type == EV_SKILL_SELECTED:
            selected = payload.get("selected") or []
            skill_selected += len(selected)
            skill_considered += len(selected) + len(payload.get("rejected") or [])
        else:
            memory_hits += int(payload.get("injected") or 0)

    candidates, manual = (
        db.query(
            func.count(),
            func.count(func.nullif(EvolutionCandidate.approved_by, "")),
        )
        .filter(*created_within(EvolutionCandidate))
        .one()
    )

    return {
        "cycle": index,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "episodes": episodes,
        "skill_reuse_rate": _rate(skill_selected, skill_considered),
        "memory_coverage": _rate(memory_hits, episodes),
        "orchestration_efficiency": _rate(succeeded, graded),
        "human_intervention_rate": _rate(manual, candidates),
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
