"""Credit assignment — decide whether to update and which target is responsible."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Tuple

from core.evolution.constants import (
    ASSET_MEMORY, ASSET_MODEL, ASSET_ONTOLOGY, ASSET_PROMPT, ASSET_SKILL, T_ORCHESTRATION,
)

logger = logging.getLogger(__name__)

T_RETRIEVAL = "retrieval"
T_ENVIRONMENT = "environment"
T_NO_UPDATE = "no_update"

ALL_TARGETS: Tuple[str, ...] = (
    ASSET_MEMORY, ASSET_SKILL, T_ORCHESTRATION, ASSET_ONTOLOGY, ASSET_PROMPT,
    T_RETRIEVAL, ASSET_MODEL, T_ENVIRONMENT, T_NO_UPDATE,
)
NON_ASSET_TARGETS = frozenset({T_RETRIEVAL, ASSET_MODEL, T_ENVIRONMENT, T_NO_UPDATE})
MIN_CONFIDENCE = 0.45
UNIDENTIFIABLE_MARGIN = 0.08
VERDICT_UNIDENTIFIABLE = "unidentifiable"
VERDICT_AGGREGATE = "aggregate_observation"

_REASONS = {
    ASSET_MEMORY: "当前请求与注入记忆存在显式冲突",
    ASSET_SKILL: "出现稳定重复的工具子序列，存在可沉淀的过程知识",
    T_ORCHESTRATION: "过程停滞：重复动作、无产出增量",
    ASSET_ONTOLOGY: "同一规则重复拒绝且有误报证据",
    ASSET_PROMPT: "提示词未声明当前指令优先",
    T_RETRIEVAL: "知识库检索为空——补文档，不是改技能",
    ASSET_MODEL: "失败集中在该模型能力边界",
    T_ENVIRONMENT: "外部工具/接口故障，属环境问题，不生成候选",
    T_NO_UPDATE: "无充分证据支持任何持久修改",
}
_EVIDENCE_FIELDS = (
    "memory_injected", "memory_conflicts_current_request", "repeated_tool_subsequence",
    "loop_stagnation", "no_diff_iterations", "step_order_suspect", "gate_denied_count",
    "gate_false_positive_evidence", "kb_empty_result", "tool_5xx_count", "tool_schema_error",
    "model_capability_miss", "skill_selected_count", "skill_rejected_count", "prompt_missing_priority_rule",
)


@dataclass
class CreditFeatures:
    """Observable signals read by credit assignment rules."""

    outcome_verdict: str = "unknown"
    outcome_confidence: float = 0.0
    memory_injected: int = 0
    memory_conflicts_current_request: bool = False
    memory_degraded_reason: str = ""
    repeated_tool_subsequence: bool = False
    skill_selected_count: int = 0
    skill_rejected_count: int = 0
    loop_stagnation: bool = False
    no_diff_iterations: int = 0
    step_order_suspect: bool = False
    gate_denied_count: int = 0
    gate_false_positive_evidence: bool = False
    kb_empty_result: bool = False
    tool_5xx_count: int = 0
    tool_schema_error: bool = False
    model_capability_miss: bool = False
    prompt_missing_priority_rule: bool = False

    def evidence_count(self) -> int:
        return sum(1 for name in _EVIDENCE_FIELDS if getattr(self, name))


@dataclass
class CreditDecision:
    """One reconstructible attribution verdict."""

    selected: str = T_NO_UPDATE
    scores: Dict[str, float] = field(default_factory=dict)
    confidence: float = 0.0
    explanation: str = ""
    verdict: str = ""
    also_implicated: List[str] = field(default_factory=list)
    features: Dict[str, Any] = field(default_factory=dict)
    assigner_version: str = "rules-1"

    @property
    def may_produce_candidate(self) -> bool:
        return (
            self.selected not in NON_ASSET_TARGETS
            and self.verdict != VERDICT_UNIDENTIFIABLE
            and self.confidence >= MIN_CONFIDENCE
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "selected": self.selected,
            "scores": {k: round(v, 3) for k, v in self.scores.items()},
            "confidence": round(self.confidence, 3),
            "explanation": self.explanation,
            "verdict": self.verdict,
            "also_implicated": list(self.also_implicated),
            "features": self.features,
            "assigner_version": self.assigner_version,
            "may_produce_candidate": self.may_produce_candidate,
        }


def _score_targets(f: CreditFeatures) -> Dict[str, float]:
    scores: Dict[str, float] = {t: 0.0 for t in ALL_TARGETS}
    if f.kb_empty_result:
        scores[T_RETRIEVAL] += 0.75
    if f.tool_schema_error:
        scores[T_ENVIRONMENT] += 0.80
    if f.tool_5xx_count >= 2:
        scores[T_ENVIRONMENT] += 0.65
    elif f.tool_5xx_count == 1:
        scores[T_ENVIRONMENT] += 0.30
    if f.model_capability_miss:
        scores[ASSET_MODEL] += 0.70

    if f.memory_conflicts_current_request:
        scores[ASSET_MEMORY] += 0.70
        scores[ASSET_PROMPT] += 0.25
    if f.memory_injected and f.outcome_verdict == "failed":
        scores[ASSET_MEMORY] += 0.15

    if f.repeated_tool_subsequence:
        scores[ASSET_SKILL] += 0.65
        scores[T_ORCHESTRATION] += 0.20
    if f.skill_rejected_count and not f.skill_selected_count and f.outcome_verdict == "failed":
        scores[ASSET_SKILL] += 0.20

    if f.loop_stagnation:
        scores[T_ORCHESTRATION] += 0.60
    if f.no_diff_iterations >= 2:
        scores[T_ORCHESTRATION] += 0.25
    if f.step_order_suspect:
        scores[T_ORCHESTRATION] += 0.45

    if f.gate_false_positive_evidence and f.gate_denied_count >= 2:
        scores[ASSET_ONTOLOGY] += 0.70
    elif f.gate_denied_count >= 3:
        scores[ASSET_ONTOLOGY] += 0.35

    if f.prompt_missing_priority_rule:
        scores[ASSET_PROMPT] += 0.55

    if f.outcome_verdict == "success":
        scores[T_NO_UPDATE] += 0.80
    elif f.outcome_verdict == "unknown":
        scores[T_NO_UPDATE] += 0.45
    return scores


def _explain(selected: str, f: CreditFeatures) -> str:
    return _REASONS.get(selected, "")


def aggregate_finding(*, target: str, explanation: str, confidence: float, evidence_count: int) -> CreditDecision:
    """Build a CreditDecision for an aggregate observation across many runs."""
    return CreditDecision(
        selected=target, scores={target: round(confidence, 3)}, confidence=round(confidence, 3),
        explanation=explanation, verdict=VERDICT_AGGREGATE,
        features={"evidence_count": int(evidence_count), "kind": "aggregate"}, assigner_version="aggregate-1",
    )


def confidence_from_evidence(count: int, *, saturates_at: int = 30) -> float:
    """Linear evidence-scaled confidence capped below 1.0."""
    if count <= 0:
        return 0.0
    return min(0.9, 0.35 + 0.55 * min(1.0, count / max(1, saturates_at)))


def assign_credit(features: CreditFeatures) -> CreditDecision:
    """Deterministically assign attribution to one target or decline with NO_UPDATE."""
    scores = _score_targets(features)
    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    top, top_score = ranked[0]
    second, second_score = ranked[1] if len(ranked) > 1 else (T_NO_UPDATE, 0.0)
    breadth = min(1.0, features.evidence_count() / 3.0)
    confidence = round(min(1.0, top_score) * (0.7 + 0.3 * breadth) * max(0.75, features.outcome_confidence or 0.75), 4)
    also = [name for name, value in ranked[1:4] if value >= 0.15]
    feat_dict = features.__dict__.copy()

    if top_score > 0 and (top_score - second_score) < UNIDENTIFIABLE_MARGIN and top != T_NO_UPDATE:
        return CreditDecision(
            selected=T_NO_UPDATE, scores=scores, confidence=confidence, verdict=VERDICT_UNIDENTIFIABLE,
            explanation=f"证据无法区分 {top} 与 {second}，不做归因", also_implicated=[top, second], features=feat_dict,
        )
    if top_score <= 0 or confidence < MIN_CONFIDENCE:
        return CreditDecision(
            selected=T_NO_UPDATE, scores=scores, confidence=confidence,
            explanation="置信度不足，落 No-Update", also_implicated=also, features=feat_dict,
        )
    return CreditDecision(
        selected=top, scores=scores, confidence=confidence,
        explanation=_explain(top, features), also_implicated=also, features=feat_dict,
    )
