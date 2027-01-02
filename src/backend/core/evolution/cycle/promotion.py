"""Promote recurring tool sequences into skill proposals and find overlapping skills."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.evolution.assessment.similarity import cluster_intents
from core.evolution.constants import (
    METHOD_NONE,
    MIN_SUPPORT,
    PATTERN_SUCCESS_SUBSEQUENCE,
    SKILL_MIN_SUCCESS_RATE,
)
from core.evolution.cycle import patterns

MIN_TOOL_SEQUENCE_LEN = 3
INTENT_COHESION_RATIO = 0.6

logger = logging.getLogger(__name__)


@dataclass
class PromotionProposal:
    """A promotion the chain wants to make, before it becomes an IR candidate."""

    signature: str
    support: int
    rationale: str
    payload: Dict[str, Any] = field(default_factory=dict)


def dominant_shared_intent(
    pattern: patterns.Pattern,
    episodes: Optional[Sequence[Dict[str, Any]]],
    *,
    support_floor: int,
):
    """Return the dominant shared intent cluster behind a pattern's supporting episodes, or None."""
    if not episodes:
        return None
    wanted = {str(e) for e in pattern.episode_ids}
    supporting = [e for e in episodes if str(e.get("episode_id") or "") in wanted]
    if len(supporting) < support_floor:
        return None

    clusters, method = cluster_intents(supporting, min_support=2)
    if method == METHOD_NONE or not clusters:
        return None
    top = clusters[0]
    if (
        len(top.episode_ids) < support_floor
        or len(top.episode_ids) / len(supporting) < INTENT_COHESION_RATIO
        or top.occasions < support_floor
    ):
        return None
    return top


def promote_tool_sequence_to_skill(
    pattern: patterns.Pattern,
    *,
    episodes: Optional[Sequence[Dict[str, Any]]] = None,
    min_support: Optional[int] = None,
    skill_credit: float = 0.0,
    workflow_credit: float = 0.0,
) -> Optional[PromotionProposal]:
    """Compile a recurring successful tool sequence with shared intent into a skill proposal."""
    if pattern.kind != PATTERN_SUCCESS_SUBSEQUENCE or not pattern.tool_sequence:
        return None
    support_floor = MIN_SUPPORT if min_support is None else int(min_support)
    if len(pattern.tool_sequence) < MIN_TOOL_SEQUENCE_LEN:
        logger.info(
            "[promotion] skipping %s: %d-step sequence is below the SOP floor",
            pattern.signature,
            len(pattern.tool_sequence),
        )
        return None
    if pattern.support < support_floor or pattern.success_rate < SKILL_MIN_SUCCESS_RATE:
        return None
    if workflow_credit > skill_credit:
        logger.info(
            "[promotion] skipping skill promotion for %s: workflow credit higher", pattern.signature
        )
        return None

    intent = dominant_shared_intent(pattern, episodes, support_floor=support_floor)
    if intent is None:
        logger.info(
            "[promotion] skipping %s: supporting episodes share no intent — a recurring sequence without a recurring request is not an SOP",
            pattern.signature,
        )
        return None
    intent_ids = set(intent.episode_ids)
    covered = [e for e in pattern.episode_ids if e in intent_ids]
    return PromotionProposal(
        signature=pattern.signature,
        support=len(covered),
        rationale=(
            f"「{intent.representative[:40]}」类请求在 {intent.occasions} 次独立会话中"
            f"反复出现，每次都以同一 {len(pattern.tool_sequence)} 步工具序列成功完成"
            f"（{len(covered)} 个 Episode，成功率 {pattern.success_rate:.0%}）——"
            "同类意图 + 稳定做法，具备沉淀为 SOP 的共性"
        ),
        payload={
            "tool_sequence": pattern.tool_sequence,
            "episode_ids": covered[:20],
            "intent": intent.representative,
            "occasions": intent.occasions,
        },
    )


def find_overlaps(
    signatures: Dict[str, List[str]], *, min_shared: int = 2
) -> List[Tuple[str, str, int]]:
    """Return pairs of assets sharing at least ``min_shared`` declared tools."""
    overlaps: List[Tuple[str, str, int]] = []
    asset_ids = sorted(signatures)
    tools = {asset_id: set(names) for asset_id, names in signatures.items()}
    for i, a in enumerate(asset_ids):
        for b in asset_ids[i + 1 :]:
            shared = len(tools[a] & tools[b])
            if shared >= min_shared:
                overlaps.append((a, b, shared))
    return overlaps
