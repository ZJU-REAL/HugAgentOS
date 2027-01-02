"""One fleet-wide evolution pass: discover, attribute, promote, validate, persist."""

from __future__ import annotations

import hashlib
import logging
from typing import Any, Dict, List, Optional, Sequence

from core.evolution.assessment.similarity import shared_embeddings
from core.evolution.constants import (
    PATTERN_SUCCESS_SUBSEQUENCE,
    STATUS_CREATED,
    STATUS_DRY_RUN,
    STATUS_REJECTED,
)
from core.evolution.cycle import engines, episode_views, ordering, patterns
from core.evolution.cycle.candidates import records as candidate_records
from core.evolution.cycle.candidates.skill import (
    SkillCandidateSpec,
    create_skill_candidate,
)
from core.evolution.cycle.readiness import check_readiness
from core.evolution.edition import cross_user_mining_available
from core.evolution.evidence.credit import assign_credit

logger = logging.getLogger(__name__)


def _record_outcome(
    report: Dict[str, Any],
    outcome: Dict[str, Any],
    signature: str,
    *,
    kind: Optional[str] = None,
) -> str:
    status = str(outcome.get("status") or "")
    extra = {"kind": kind} if kind else {}
    if status == STATUS_REJECTED:
        report["rejected"].append({"signature": signature, "code": outcome.get("code")})
    elif status == STATUS_DRY_RUN:
        report["candidates"].append({"dry_run": True, "signature": signature, **extra})
    elif status == STATUS_CREATED:
        report["candidates"].append(
            {
                "candidate_id": outcome["candidate_id"],
                "signature": signature,
                "evidence_pack_id": outcome.get("pack_id", ""),
                **extra,
            }
        )
    return status


def _new_report(**extra: Any) -> Dict[str, Any]:
    return {
        "episodes": 0,
        "patterns": 0,
        "candidates": [],
        "rejected": [],
        "no_update": 0,
        **extra,
    }


def run_evolution_cycle(*, limit: int = 500, dry_run: bool = False) -> Dict[str, Any]:
    """One fleet-wide pass: discover -> attribute -> promote -> validate -> persist."""
    if not cross_user_mining_available():
        logger.info("[evolution-loop] cross-user mining unavailable; personal only")
        return _new_report(skipped="cross_user_mining_requires_enterprise")

    readiness = check_readiness()
    if not readiness.ready:
        logger.warning("[evolution-loop] not ready, refusing to run: %s", readiness.blocking)
        return _new_report(skipped="not_ready", readiness=readiness.to_dict())

    report = _new_report(proposals=0, readiness=readiness.to_dict())
    views = episode_views.load_episode_views(limit=limit)
    report["episodes"] = len(views)
    if not views:
        return report

    with shared_embeddings():
        discovered = patterns.discover_patterns(views)
        report["patterns"] = len(discovered)
        constraints = ordering.extract_ordering_constraints(views)
        report["ordering_constraints"] = [c.to_dict() for c in constraints]

        report["no_update"] += _unexplained(discovered)
        covered = _sequence_candidates(discovered, constraints, views, report, dry_run=dry_run)
        if orphans := candidate_records.uncovered_constraints(constraints, covered):
            _rules_candidate(orphans, views, report, dry_run=dry_run)
        report.update(engines.run_fleet_engines(views, dry_run=dry_run))
    logger.info(
        "[evolution-loop] cycle done: episodes=%d patterns=%d candidates=%d no_update=%d",
        report["episodes"],
        report["patterns"],
        len(report["candidates"]),
        report["no_update"],
    )
    return report


def _unexplained(discovered: Sequence[patterns.Pattern]) -> int:
    """Patterns other than a successful tool sequence whose cause cannot be told: no change follows."""
    return sum(
        1
        for pattern in discovered
        if not (pattern.kind == PATTERN_SUCCESS_SUBSEQUENCE and pattern.tool_sequence)
        and not assign_credit(candidate_records.features_for(pattern)).may_produce_candidate
    )


def _sequence_candidates(
    discovered: Sequence[patterns.Pattern],
    constraints: Sequence[ordering.OrderingConstraint],
    views: List[Dict[str, Any]],
    report: Dict[str, Any],
    *,
    dry_run: bool,
) -> List[List[str]]:
    """A skill candidate per sequence worth one; returns the tool sequences that became one."""
    covered: List[List[str]] = []
    for judged in candidate_records.judged_sequences(discovered, views, report):
        spec = _fleet_skill_spec(
            "auto-",
            judged.proposal.signature,
            hypothesis=judged.proposal.rationale,
            views=judged.supporting,
            tool_sequence=judged.tools,
            ordering_constraints=judged.rules_within(constraints),
        )
        outcome = create_skill_candidate(spec, credit=judged.credit, dry_run=dry_run)
        if _record_outcome(report, outcome, judged.proposal.signature) == STATUS_CREATED:
            covered.append(judged.tools)
    return covered


def _rules_candidate(
    rules: List[ordering.OrderingConstraint],
    views: List[Dict[str, Any]],
    report: Dict[str, Any],
    *,
    dry_run: bool,
) -> None:
    """One candidate carrying the ordering rules no sequence candidate would bring to the runtime."""
    decision = assign_credit(candidate_records.features_for_ordering_rules(rules))
    if not decision.may_produce_candidate:
        report["no_update"] += 1
        return
    supporting = [
        view
        for view in views
        if view.get("verdict") == "success"
        and any({rule.before, rule.after} <= set(view.get("tool_sequence") or []) for rule in rules)
    ]
    signature = "|".join(sorted(f"{rule.before}<{rule.after}" for rule in rules))
    spec = _fleet_skill_spec(
        "auto-rules-",
        signature,
        hypothesis=(
            f"{len(rules)} 条工具顺序约束在 {len(supporting)} 条成功执行中稳定成立且跨多种工具组合复现，"
            "但规划阶段每次仍可能排错"
        ),
        views=supporting,
        tool_sequence=[],
        ordering_constraints=[rule.to_dict() for rule in rules],
    )
    outcome = create_skill_candidate(spec, credit=decision.to_dict(), dry_run=dry_run)
    if _record_outcome(report, outcome, signature, kind="ordering_rules") != STATUS_REJECTED:
        report["proposals"] += 1


def _fleet_skill_spec(prefix: str, signature: str, **evidence: Any) -> SkillCandidateSpec:
    """A skill for everyone; it is named by what it repeats, so the next cycle finds it again."""
    views = evidence["views"]
    return SkillCandidateSpec(
        asset_id=prefix + hashlib.sha256(signature.encode("utf-8")).hexdigest()[:12],
        proposer="promotion_chain",
        tenant_id=str((views[0].get("tenant_id") if views else "") or "default"),
        write_document=False,
        **evidence,
    )
