"""Promote recurring sequences, procedures and skill combinations into proposals."""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.evolution import constants as evolution_constants
from core.evolution.constants import PATTERN_SUCCESS_SUBSEQUENCE, SKILL_MIN_SUCCESS_RATE
from core.evolution.cycle import patterns, promotion_types

MIN_TOOL_SEQUENCE_LEN = 3
INTENT_COHESION_RATIO = 0.6
PROCEDURAL_MIN_OCCURRENCES = 3
PROCEDURAL_MIN_SUCCESS_RATE = 0.6

logger = logging.getLogger(__name__)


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

    from core.evolution.assessment.similarity import cluster_intents
    from core.evolution.constants import METHOD_NONE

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
    existing_skill_signatures: Optional[Dict[str, str]] = None,
) -> Optional[promotion_types.PromotionProposal]:
    """Compile a recurring successful tool sequence with shared intent into a skill proposal."""
    if pattern.kind != PATTERN_SUCCESS_SUBSEQUENCE or not pattern.tool_sequence:
        return None
    support_floor = evolution_constants.MIN_SUPPORT if min_support is None else int(min_support)
    if len(pattern.tool_sequence) < MIN_TOOL_SEQUENCE_LEN:
        logger.info("[promotion] skipping %s: %d-step sequence is below the SOP floor", pattern.signature, len(pattern.tool_sequence))
        return None
    if pattern.support < support_floor or pattern.success_rate < SKILL_MIN_SUCCESS_RATE:
        return None
    if workflow_credit > skill_credit:
        logger.info("[promotion] skipping skill promotion for %s: workflow credit higher", pattern.signature)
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
    return promotion_types.PromotionProposal(
        from_layer="episode",
        to_layer="skill",
        signature=pattern.signature,
        support=len(covered),
        rationale=(
            f"「{intent.representative[:40]}」类请求在 {intent.occasions} 次独立会话中"
            f"反复出现，每次都以同一 {len(pattern.tool_sequence)} 步工具序列成功完成"
            f"（{len(covered)} 个 Episode，成功率 {pattern.success_rate:.0%}）——"
            "同类意图 + 稳定做法，具备沉淀为 SOP 的共性"
        ),
        source_refs=[],
        payload={
            "tool_sequence": pattern.tool_sequence,
            "episode_ids": covered[:20],
            "intent": intent.representative,
            "occasions": intent.occasions,
            "co_retrieved_memory_refs": list(pattern.memory_refs),
        },
        patch_target=(existing_skill_signatures or {}).get(pattern.signature),
    )


def promote_procedural_memory_to_skill(
    *,
    memories: Sequence[Dict[str, Any]],
    intent_cluster: Dict[str, Any],
    occurrences: int,
    success_rate: float,
    plan_variety: int,
    existing_skill_id: Optional[str] = None,
) -> Optional[promotion_types.PromotionProposal]:
    """Compile recurring procedural memories into a skill proposal."""
    procedural = [
        m for m in memories
        if str(m.get("memory_type") or "") == "procedural" and str(m.get("content") or "").strip()
    ]
    if (
        not procedural
        or occurrences < PROCEDURAL_MIN_OCCURRENCES
        or success_rate < PROCEDURAL_MIN_SUCCESS_RATE
        or plan_variety < 2
    ):
        return None

    representative = str(intent_cluster.get("representative") or "")
    refs = [str(m.get("ref") or "") for m in procedural if m.get("ref")]
    return promotion_types.PromotionProposal(
        from_layer="memory",
        to_layer="skill",
        signature="proc:" + "|".join(sorted(str(m.get("ref") or "") for m in procedural)),
        support=occurrences,
        rationale=(
            f"「{representative[:40]}」类请求出现 {occurrences} 次、成功率 "
            f"{success_rate:.0%}，却用了 {plan_variety} 种不同做法；"
            f"其中 {len(procedural)} 条做法/口径已被反复检索，应编译为一次性装配的技能"
        ),
        source_refs=refs,
        payload={
            "procedures": [
                {"rule": str(m.get("content") or ""), "why": str(m.get("why") or ""), "applies_to": str(m.get("applies_to") or "")}
                for m in procedural
            ],
            "episode_ids": [str(e) for e in (intent_cluster.get("episode_ids") or [])][:20],
            "intent": representative,
            "memory_refs": refs,
        },
        patch_target=existing_skill_id,
    )


def find_overlaps(signatures: Dict[str, List[str]], *, min_shared: int = 2) -> List[Tuple[str, str, int]]:
    """Return pairs of assets sharing at least ``min_shared`` declared tools."""
    overlaps: List[Tuple[str, str, int]] = []
    asset_ids = sorted(signatures)
    for i, a in enumerate(asset_ids):
        set_a = set(signatures[a])
        for b in asset_ids[i + 1 :]:
            shared = len(set_a & set(signatures[b]))
            if shared >= min_shared:
                overlaps.append((a, b, shared))
    return overlaps
