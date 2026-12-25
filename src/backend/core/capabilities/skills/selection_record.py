"""Skill-selection evidence: which skills a run was offered and why each other one lost.

Without it "never selected" (fix routing) cannot be told apart from "selected but did
not help" (fix the skill), so skill attribution has nothing to work from.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

REASON_NOT_RELEVANT = "not_relevant"
REASON_RANKED_OUT = "ranked_out"  # relevant enough, but outside top-K
REASON_SELECTOR_UNAVAILABLE = "selector_unavailable"


@dataclass
class SkillCandidate:
    skill_id: str
    score: Optional[float] = None
    selected: bool = False
    reason: str = ""
    rank: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class SkillSelection:
    """The full outcome of one selection pass."""

    selected_ids: List[str] = field(default_factory=list)
    candidates: List[SkillCandidate] = field(default_factory=list)
    strategy: str = "llm"
    # True when selection failed and we fell back to registering everything.
    degraded: bool = False
    degrade_reason: str = ""

    def to_event_payload(self) -> Dict[str, Any]:
        return {
            "strategy": self.strategy,
            "degraded": self.degraded,
            "degrade_reason": self.degrade_reason,
            "selected": list(self.selected_ids),
            "candidates": [c.to_dict() for c in self.candidates],
            "rejected": [c.skill_id for c in self.candidates if not c.selected],
        }


def build_selection(
    *,
    all_candidate_ids: List[str],
    selected_ids: List[str],
    strategy: str = "llm",
    scores: Optional[Dict[str, float]] = None,
    degraded: bool = False,
    degrade_reason: str = "",
) -> SkillSelection:
    """Assemble the record, assigning a loss reason to every rejected candidate."""
    scores = scores or {}
    chosen = list(dict.fromkeys(selected_ids))
    chosen_set = set(chosen)

    candidates = [
        SkillCandidate(skill_id=skill_id, score=scores.get(skill_id), selected=True, rank=index)
        for index, skill_id in enumerate(chosen, start=1)
    ]
    for skill_id in all_candidate_ids:
        if skill_id in chosen_set:
            continue
        if degraded:
            reason = REASON_SELECTOR_UNAVAILABLE
        else:
            reason = REASON_RANKED_OUT if skill_id in scores else REASON_NOT_RELEVANT
        candidates.append(
            SkillCandidate(skill_id=skill_id, score=scores.get(skill_id), reason=reason)
        )

    return SkillSelection(
        selected_ids=chosen,
        candidates=candidates,
        strategy=strategy,
        degraded=degraded,
        degrade_reason=degrade_reason,
    )
