"""One fleet-wide evolution pass: discover, attribute, promote, validate, persist."""
from __future__ import annotations

import hashlib
import logging
from typing import Any, Dict, List, Optional

from core.evolution.constants import ASSET_SKILL, PATTERN_SUCCESS_SUBSEQUENCE, RISK_HIGH, RISK_MEDIUM
from core.evolution.cycle import candidate_records, episode_views, graph_candidates, ordering, patterns, promotion
from core.evolution.evidence.credit import aggregate_finding, assign_credit, confidence_from_evidence

logger = logging.getLogger(__name__)


def _record_outcome(
    report: Dict[str, Any], outcome: Dict[str, Any], signature: str, *, kind: Optional[str] = None,
) -> str:
    from core.evolution.constants import STATUS_CREATED, STATUS_DRY_RUN, STATUS_REJECTED

    status = str(outcome.get("status") or "")
    extra = {"kind": kind} if kind else {}
    if status == STATUS_REJECTED:
        report["rejected"].append({"signature": signature, "code": outcome.get("code")})
    elif status == STATUS_DRY_RUN:
        report["candidates"].append({"dry_run": True, "signature": signature, **extra})
    elif status == STATUS_CREATED:
        report["candidates"].append({
            "candidate_id": outcome["candidate_id"], "signature": signature,
            "evidence_pack_id": outcome.get("pack_id", ""), **extra,
        })
    return status


def run_evolution_cycle(*, limit: int = 500, dry_run: bool = False) -> Dict[str, Any]:
    """One fleet-wide pass: discover -> attribute -> promote -> validate -> persist."""
    if not candidate_records.cross_user_mining_available():
        logger.info("[evolution-loop] cross-user mining unavailable; personal only")
        return {
            "episodes": 0, "patterns": 0, "candidates": [], "rejected": [],
            "no_update": 0, "skipped": "cross_user_mining_requires_enterprise",
        }
    from core.evolution.cycle.readiness import check_readiness

    readiness = check_readiness()
    if not readiness.ready:
        logger.warning("[evolution-loop] not ready, refusing to run: %s", readiness.blocking)
        return {
            "episodes": 0, "patterns": 0, "candidates": [], "rejected": [],
            "no_update": 0, "skipped": "not_ready", "readiness": readiness.to_dict(),
        }

    report: Dict[str, Any] = {
        "episodes": 0, "patterns": 0, "proposals": 0,
        "candidates": [], "rejected": [], "no_update": 0, "readiness": readiness.to_dict(),
    }
    views = episode_views.load_episode_views(limit=limit)
    report["episodes"] = len(views)
    if not views:
        return report

    discovered = patterns.discover_patterns(views)
    report["patterns"] = len(discovered)
    constraints = ordering.extract_ordering_constraints(views)
    report["ordering_constraints"] = [c.to_dict() for c in constraints]

    from core.evolution.assessment.sop_judge import adjudicate_sequence_sop
    from core.evolution.constants import STATUS_CREATED, STATUS_REJECTED
    from core.evolution.generators.skill_candidate_engine import SkillCandidateSpec, create_skill_candidate

    existing_signatures: Dict[str, str] = {}
    covered_tool_sets: List[List[str]] = []
    by_episode_id = {str(v.get("episode_id") or ""): v for v in views}

    for pattern in discovered:
        if pattern.kind == PATTERN_SUCCESS_SUBSEQUENCE and pattern.tool_sequence:
            decision = aggregate_finding(
                target=ASSET_SKILL,
                explanation=f"{pattern.support} 个成功 Episode 复现同一 {len(pattern.tool_sequence)} 步工具序列（成功率 {pattern.success_rate:.0%}）",
                confidence=confidence_from_evidence(pattern.support, saturates_at=10),
                evidence_count=pattern.support,
            )
        else:
            decision = assign_credit(candidate_records.features_for(pattern))
        if not decision.may_produce_candidate:
            report["no_update"] += 1
            continue

        proposal = promotion.promote_tool_sequence_to_skill(
            pattern, episodes=views,
            skill_credit=decision.scores.get("skill", 0.0),
            workflow_credit=decision.scores.get("workflow", 0.0),
            existing_skill_signatures=existing_signatures,
        )
        if proposal is None:
            continue
        report["proposals"] += 1

        asset_id = proposal.patch_target or ("auto-" + hashlib.sha256(proposal.signature.encode("utf-8")).hexdigest()[:12])
        sequence = [str(t) for t in proposal.payload.get("tool_sequence", [])]
        supporting = [by_episode_id[e] for e in (proposal.payload.get("episode_ids") or []) if e in by_episode_id]

        verdict = candidate_records.run_async(adjudicate_sequence_sop(
            representative=str(proposal.payload.get("intent") or ""),
            objectives=[str(v.get("objective") or "") for v in supporting],
            tool_sequence=sequence,
            occasions=int(proposal.payload.get("occasions") or 0),
            support=proposal.support, success_rate=pattern.success_rate,
        ))
        if not verdict.worthy:
            report["rejected"].append({
                "signature": proposal.signature,
                "code": "sop_judge_unavailable" if verdict.judge_unavailable else "sop_judge_refused",
                "reason": verdict.reason,
            })
            continue

        spec = SkillCandidateSpec(
            asset_id=asset_id, proposer="promotion_chain", hypothesis=proposal.rationale,
            views=supporting, tool_sequence=sequence,
            ordering_constraints=[c.to_dict() for c in constraints if c.before in sequence and c.after in sequence],
            operation="patch" if proposal.patch_target else "new",
            base_version="current" if proposal.patch_target else "v0",
            risk_tier=RISK_MEDIUM if proposal.patch_target else RISK_HIGH,
            scope={"level": "workspace"},
            tenant_id=str((supporting[0].get("tenant_id") if supporting else "") or "default"),
            write_document=False,
        )
        outcome = create_skill_candidate(spec, credit={**decision.to_dict(), "sop_judge": verdict.to_dict()}, dry_run=dry_run)
        if _record_outcome(report, outcome, proposal.signature) == STATUS_CREATED:
            covered_tool_sets.append(sequence)

    if orphan_rules := candidate_records.uncovered_constraints(constraints, covered_tool_sets):
        rule_decision = assign_credit(candidate_records.features_for_ordering_rules(orphan_rules))
        if not rule_decision.may_produce_candidate:
            report["no_update"] += 1
        else:
            signature = "|".join(sorted(f"{c.before}<{c.after}" for c in orphan_rules))
            supporting_views = [
                v for v in views
                if v.get("verdict") == "success"
                and any(c.before in (v.get("tool_sequence") or []) and c.after in (v.get("tool_sequence") or []) for c in orphan_rules)
            ]
            rule_spec = SkillCandidateSpec(
                asset_id="auto-rules-" + hashlib.sha256(signature.encode("utf-8")).hexdigest()[:12],
                proposer="promotion_chain",
                hypothesis=f"{len(orphan_rules)} 条工具顺序约束在 {len(supporting_views)} 条成功执行中稳定成立且跨多种工具组合复现，但规划阶段每次仍可能排错",
                views=supporting_views, tool_sequence=[], ordering_constraints=[c.to_dict() for c in orphan_rules],
                operation="new", base_version="v0", risk_tier=RISK_HIGH, scope={"level": "workspace"},
                tenant_id=str((supporting_views[0].get("tenant_id") if supporting_views else "") or "default"),
                write_document=False,
            )
            outcome = create_skill_candidate(rule_spec, credit=rule_decision.to_dict(), dry_run=dry_run)
            if _record_outcome(report, outcome, signature, kind="ordering_rules") != STATUS_REJECTED:
                report["proposals"] += 1

    report.update(graph_candidates.run_other_engines(views, dry_run=dry_run))
    logger.info(
        "[evolution-loop] cycle done: episodes=%d patterns=%d candidates=%d no_update=%d",
        report["episodes"], report["patterns"], len(report["candidates"]), report["no_update"],
    )
    return report
