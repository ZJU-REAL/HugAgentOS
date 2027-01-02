"""What a cycle can observe besides repeated tool sequences: recurring intents, skills to merge or
retire, collateral damage of activations, and memories to reorganise."""

from __future__ import annotations

import hashlib
import logging
from typing import Any, Dict, List, Optional, Sequence

from core.evolution.assessment.similarity import cluster_intents
from core.evolution.constants import (
    FINDING_CONTRADICTION,
    FINDING_DUPLICATE,
    FINDING_STALE,
    OP_MERGE,
)
from core.evolution.cycle import promotion, retirement, usage_evidence
from core.evolution.release.memory_ops import MemoryOp, partition_by_approval
from core.memory.constants import OP_REWEIGHT

logger = logging.getLogger(__name__)

_DEMOTE_MIN_HITS = 4
_DEMOTE_SUCCESS_CEILING = 0.34
_MIN_INTENT_OCCASIONS = 3
_INTENT_MIN_SUCCESS_RATE = 0.6
_MIN_PLAN_VARIETY = 2


def _asset_id(prefix: str, seed: str) -> str:
    return f"{prefix}-" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]


def intent_findings(views: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Recurring requests whose handling never settled.

    The pairing matters. Recurrence alone says the question is common;
    recurrence **with plan variety** says the system has not found a stable way
    to answer it and is paying the planning cost fresh every time. That second
    condition is what distinguishes a capability gap from a popular question.
    """
    clusters, method = cluster_intents(views, min_support=_MIN_INTENT_OCCASIONS)
    findings: List[Dict[str, Any]] = []
    for cluster in clusters:
        if cluster.occasions < _MIN_INTENT_OCCASIONS:
            # Recurrence inside one conversation is a user rephrasing after a
            # bad answer, which is evidence about that answer, not about demand.
            continue
        if cluster.plan_variety < _MIN_PLAN_VARIETY:
            # Same question, same plan, every time. Already effectively a skill;
            # writing one down adds an asset to maintain and changes nothing.
            continue
        if cluster.success_rate < _INTENT_MIN_SUCCESS_RATE:
            # Recurring *and* failing. Distilling the current plan would encode
            # the failure. This belongs to attribution, not to promotion.
            findings.append(
                {
                    "kind": "recurring_failure_intent",
                    "cluster": cluster.to_dict(),
                    "action": "no_skill_candidate",
                    "reason": (
                        f"「{cluster.representative[:30]}」类请求出现 {cluster.occasions} 次，"
                        f"但成功率只有 {cluster.success_rate:.0%}——"
                        "把当前做法蒸馏出来等于把失败固化"
                    ),
                }
            )
            continue
        findings.append(
            {
                "kind": "recurring_intent",
                "cluster": cluster.to_dict(),
                "action": "skill_candidate",
                "asset_id": _asset_id("auto-intent", cluster.representative),
                "reason": (
                    f"同一意图在 {cluster.occasions} 次独立会话中出现，却用了 "
                    f"{cluster.plan_variety} 种不同的工具序列——每次都在重新规划"
                ),
            }
        )
    return {"method": method, "clusters": len(clusters), "findings": findings}


def decremental_findings(
    views: Sequence[Dict[str, Any]],
    *,
    skill_stats: Optional[Dict[str, Dict[str, Any]]] = None,
    declared_tools: Optional[Dict[str, List[str]]] = None,
) -> Dict[str, Any]:
    """Merge, retirement and negative-transfer findings.

    ``skill_stats`` is derived from the episode views when not supplied.
    ``declared_tools`` maps skill id → the tools its own document names; overlap
    is computed from that and never from the tools observed in episodes where
    the skill happened to be loaded, which would pair every co-enabled skill.
    """
    stats = skill_stats if skill_stats is not None else usage_evidence.skill_usage_from_views(views)

    if declared_tools is None:
        declared_tools = usage_evidence.declared_tools_for(sorted(stats))

    return {
        "overlaps": [
            {"a": a, "b": b, "shared_tools": shared}
            for a, b, shared in promotion.find_overlaps(declared_tools)
        ],
        "retirements": retirement.find_retirement_candidates(stats),
        "asset_count": len(stats),
        "negative_transfer": negative_transfer_for_activations(views),
    }


def negative_transfer_for_activations(
    views: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Check each recent activation for collateral damage.

    The before/after split the detector needs is computed here from the release
    ledger, once per activated asset.
    """
    activations = usage_evidence.recent_activations()
    if not activations:
        return []

    findings: List[Dict[str, Any]] = []
    for asset_id, activated_at, related in activations:
        split = [
            {**view, "after": usage_evidence.is_after(view.get("created_at"), activated_at)}
            for view in views
            if view.get("created_at") is not None
        ]
        if not any(v["after"] for v in split) or not any(not v["after"] for v in split):
            # One-sided evidence cannot show a change.
            continue
        findings.extend(
            negative_transfer_findings(split, asset_id=asset_id, related_task_types=related)
        )
    return findings


def negative_transfer_findings(
    views: Sequence[Dict[str, Any]],
    *,
    asset_id: str = "",
    related_task_types: Sequence[str] = (),
) -> List[Dict[str, Any]]:
    """Task types that got worse after some activation, unrelated to it.

    The one failure mode of joint evolution that no single release's guardrail
    can catch: each change looks fine on the metric it was measured against, and
    the damage shows up somewhere nobody was looking.
    """
    by_type_before: Dict[str, List[bool]] = {}
    by_type_after: Dict[str, List[bool]] = {}
    for view in views:
        target = by_type_after if view.get("after") else by_type_before
        target.setdefault(str(view.get("task_type") or "chat"), []).append(
            view.get("verdict") == "success"
        )

    def rates(source: Dict[str, List[bool]]) -> Dict[str, float]:
        return {k: sum(v) / len(v) for k, v in source.items()}

    findings = retirement.detect_negative_transfer(
        asset_id=asset_id or "unspecified",
        # Only *unrelated* task types are examined. A dip on the task the change
        # targeted is an ordinary regression its own guardrail catches; the
        # dangerous case is collateral damage where nobody is looking.
        related_task_types=list(related_task_types),
        before=rates(by_type_before),
        after=rates(by_type_after),
    )
    return [f.to_dict() for f in findings]


def _inventory_ops(scan_findings: Sequence[Any]) -> List[MemoryOp]:
    """What an actual scan of the store suggests."""
    ops: List[MemoryOp] = []
    for finding in scan_findings:
        refs = [str(ref) for ref in finding.refs]
        if finding.kind == FINDING_DUPLICATE and len(refs) >= 2:
            # The second entry loses. Content is not rewritten and nothing is
            # removed — the survivor already says the same thing.
            ops.append(
                MemoryOp(
                    operation=OP_MERGE,
                    memory_ref=refs[1],
                    reason=finding.reason,
                    before={"injected": True, "duplicate_of": refs[0]},
                    after={"injected": False, "superseded_by": refs[0]},
                )
            )
        elif finding.kind == FINDING_STALE and refs:
            ops.append(_reweight(refs[0], 0.7, finding.reason))
    return ops


def _failing_ops(retrieved: Dict[str, int], helped: Dict[str, int]) -> List[MemoryOp]:
    """Memories injected often and associated with failure. Down-weighted, never deleted: a wrong
    reweight is recoverable and a wrong deletion is not."""
    return [
        _reweight(
            ref,
            0.5,
            f"被注入 {count} 次，其中仅 {helped.get(ref, 0)} 次所在回答成功"
            "——检索到它并没有帮上忙",
        )
        for ref, count in retrieved.items()
        if count >= _DEMOTE_MIN_HITS and helped.get(ref, 0) / count <= _DEMOTE_SUCCESS_CEILING
    ]


def _reweight(ref: str, weight: float, reason: str) -> MemoryOp:
    return MemoryOp(
        operation=OP_REWEIGHT,
        memory_ref=ref,
        reason=reason,
        before={"weight": 1.0},
        after={"weight": weight},
    )


def memory_findings(
    views: Sequence[Dict[str, Any]], *, scan_findings: Sequence[Any] = ()
) -> Dict[str, Any]:
    """Reorganisation proposals for the memory layer.

    * **inventory** (``scan_findings``): duplicates, contradictions and stale
      entries, read from the store;
    * **behaviour** (``views``): memories that keep being injected into turns that
      fail. Judged by the outcome of those turns, never by the count alone.
    """
    retrieved: Dict[str, int] = {}
    helped: Dict[str, int] = {}
    for view in views:
        for ref in view.get("memory_refs") or []:
            key = str(ref)
            retrieved[key] = retrieved.get(key, 0) + 1
            if view.get("verdict") == "success":
                helped[key] = helped.get(key, 0) + 1

    ops = _inventory_ops(scan_findings) + _failing_ops(retrieved, helped)
    auto, needs_review = partition_by_approval(ops)
    return {
        "distinct_memories_retrieved": len(retrieved),
        "merge_proposals": sum(1 for op in ops if op.operation == OP_MERGE),
        "reweight_proposals": sum(1 for op in ops if op.operation == OP_REWEIGHT),
        # Neither side is automatically right; reported for a human.
        "contradictions": [
            finding.to_dict() for finding in scan_findings if finding.kind == FINDING_CONTRADICTION
        ],
        # Reported separately because the split *is* the governance boundary:
        # reweighting is reversible and may proceed, merging changes what gets
        # injected and may not.
        "auto_applicable": [op.to_dict() for op in auto],
        "needs_review": [op.to_dict() for op in needs_review],
        "ops": ops,
    }


def collect_findings(
    views: Sequence[Dict[str, Any]], *, scan_findings: Sequence[Any] = ()
) -> Dict[str, Any]:
    """Every section independently guarded, so one failure costs no other its findings."""
    report: Dict[str, Any] = {}
    for name, find in (
        ("intent", lambda: intent_findings(views)),
        ("decremental", lambda: decremental_findings(views)),
        ("memory", lambda: memory_findings(views, scan_findings=scan_findings)),
    ):
        try:
            report[name] = find()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[cycle-extras] %s pass failed: %s", name, exc)
            report[name] = {"error": str(exc)}
    return report
