"""Cluster episodes into recurring patterns."""
from __future__ import annotations
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Dict, List, Sequence
from core.evolution import constants as evolution_constants
from core.evolution.constants import (
    PATTERN_REPEATED_FAILURE,
    PATTERN_SUCCESS_SUBSEQUENCE,
    SKILL_MIN_SUCCESS_RATE,
)

WORKFLOW_MIN_COMBO_FREQUENCY = 5


@dataclass
class Pattern:
    """A recurring shape found across episodes."""

    kind: str
    signature: str
    support: int
    episode_ids: List[str] = field(default_factory=list)
    success_rate: float = 0.0
    tool_sequence: List[str] = field(default_factory=list)
    skill_sequence: List[str] = field(default_factory=list)


def pattern_signature(items: Sequence[str]) -> str:
    return "→".join(items)


def discover_patterns(episodes: List[Dict[str, Any]]) -> List[Pattern]:
    """Cluster episodes into recurring shapes.

    ``episodes`` are plain dicts so this stays testable without a database and
    usable over backfilled history (which has no asset bundle and therefore
    cannot be replayed, but is perfectly good for finding patterns).
    """
    by_tool_seq: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    by_skill_seq: Dict[str, List[Dict[str, Any]]] = defaultdict(list)

    for episode in episodes:
        tools = [str(t) for t in (episode.get("tool_sequence") or [])]
        skills = [str(s) for s in (episode.get("skill_sequence") or [])]
        if tools:
            by_tool_seq[pattern_signature(tools)].append(episode)
        if len(skills) >= 2:
            by_skill_seq[pattern_signature(skills)].append(episode)

    patterns: List[Pattern] = []

    for signature, group in by_tool_seq.items():
        successes = [e for e in group if e.get("verdict") == "success"]
        failures = [e for e in group if e.get("verdict") == "failed"]
        rate = len(successes) / len(group)

        if len(successes) >= evolution_constants.MIN_SUPPORT and rate >= SKILL_MIN_SUCCESS_RATE:
            patterns.append(
                Pattern(
                    kind=PATTERN_SUCCESS_SUBSEQUENCE,
                    signature=signature,
                    support=len(successes),
                    episode_ids=[e.get("episode_id", "") for e in successes],
                    success_rate=rate,
                    tool_sequence=signature.split("→"),
                )
            )
        if len(failures) >= evolution_constants.MIN_SUPPORT:
            patterns.append(
                Pattern(
                    kind=PATTERN_REPEATED_FAILURE,
                    signature=signature,
                    support=len(failures),
                    episode_ids=[e.get("episode_id", "") for e in failures],
                    success_rate=rate,
                    tool_sequence=signature.split("→"),
                )
            )

    for signature, group in by_skill_seq.items():
        if len(group) >= max(WORKFLOW_MIN_COMBO_FREQUENCY, evolution_constants.MIN_SUPPORT):
            successes = [e for e in group if e.get("verdict") == "success"]
            patterns.append(
                Pattern(
                    kind=PATTERN_SUCCESS_SUBSEQUENCE,
                    signature=signature,
                    support=len(group),
                    episode_ids=[e.get("episode_id", "") for e in group],
                    success_rate=len(successes) / len(group),
                    skill_sequence=signature.split("→"),
                )
            )

    return patterns
