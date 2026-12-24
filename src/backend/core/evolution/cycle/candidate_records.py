"""Persist candidates and derive their attribution features."""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Sequence

from core.db.engine import SessionLocal
from core.db.models.evolution import EvolutionCandidate
from core.evolution.constants import ASSET_SKILL, DRAFT, PATTERN_REPEATED_FAILURE
from core.evolution.cycle import patterns
from core.evolution.evidence.credit import (
    CreditDecision,
    CreditFeatures,
    aggregate_finding,
    confidence_from_evidence,
)
from core.evolution.ir import EvolutionIR, InvariantViolation, new_candidate_id, validate_ir

logger = logging.getLogger(__name__)


def features_for(pattern: patterns.Pattern) -> CreditFeatures:
    """Translate a discovered pattern into attribution features."""
    if pattern.kind == PATTERN_REPEATED_FAILURE:
        return CreditFeatures(
            outcome_verdict="failed",
            outcome_confidence=0.8,
            loop_stagnation=True,
            no_diff_iterations=2,
        )
    return CreditFeatures(outcome_verdict="unknown", outcome_confidence=0.3)


def sequence_finding(pattern: patterns.Pattern, *, observed_in: str = "") -> CreditDecision:
    """The credit a recurring successful tool sequence earns as a skill."""
    return aggregate_finding(
        target=ASSET_SKILL,
        explanation=(
            f"{pattern.support} 个成功 Episode 复现同一 {len(pattern.tool_sequence)} 步工具序列"
            f"（成功率 {pattern.success_rate:.0%}）{observed_in}"
        ),
        confidence=confidence_from_evidence(pattern.support, saturates_at=10),
        evidence_count=pattern.support,
    )


def judge_sequence(
    pattern: patterns.Pattern,
    proposal: Any,
    objectives: List[str],
    report: Dict[str, Any],
) -> Optional[Any]:
    """The model's verdict when it finds the sequence worth a skill; a refusal goes into ``report``."""
    from core.evolution.assessment.sop_judge import adjudicate_sequence_sop

    verdict = run_async(
        adjudicate_sequence_sop(
            representative=str(proposal.payload.get("intent") or ""),
            objectives=objectives,
            tool_sequence=[str(t) for t in proposal.payload.get("tool_sequence", [])],
            occasions=int(proposal.payload.get("occasions") or 0),
            support=proposal.support,
            success_rate=pattern.success_rate,
        )
    )
    if verdict.worthy:
        return verdict
    report["rejected"].append(
        {
            "signature": proposal.signature,
            "code": "sop_judge_unavailable" if verdict.judge_unavailable else "sop_judge_refused",
            "reason": verdict.reason,
        }
    )
    return None


def features_for_ordering_rules(constraints: List[Any]) -> CreditFeatures:
    """Attribution features for stable pairwise tool orderings."""
    support = max((int(getattr(c, "support", 0) or 0) for c in constraints), default=0)
    contexts = max((int(getattr(c, "contexts", 0) or 0) for c in constraints), default=0)
    return CreditFeatures(
        outcome_verdict="failed",
        outcome_confidence=min(0.9, 0.6 + 0.05 * support + 0.05 * contexts),
        repeated_tool_subsequence=True,
    )


def uncovered_constraints(constraints: List[Any], covered_tool_sets: List[Any]) -> List[Any]:
    """Rules that no sequence candidate would carry into the runtime."""
    return [
        c
        for c in constraints
        if not any({c.before, c.after} <= set(tools) for tools in covered_tool_sets)
    ]


def persist_candidate(
    ir: EvolutionIR,
    *,
    credit: Dict[str, Any],
    proposer: str,
    evidence_refs: List[str],
    evidence_pack_id: Optional[str] = None,
    log_tag: str = "[evolution-loop]",
) -> Optional[str]:
    """Store a candidate, collapsing duplicates rather than failing on them."""
    from core.evolution.evidence import lineage

    decision_id = lineage.record_credit_decision(
        credit, episode_id=(evidence_refs[0] if evidence_refs else "")
    )
    stored_credit = {**credit, "decision_id": decision_id}
    checksum = ir.change_checksum()
    try:
        with SessionLocal() as db:
            existing = (
                db.query(EvolutionCandidate)
                .filter(
                    EvolutionCandidate.target_kind == ir.target_kind,
                    EvolutionCandidate.target_asset_id == ir.target_asset_id,
                    EvolutionCandidate.base_version_id == (ir.base_version or None),
                    EvolutionCandidate.change_checksum == checksum,
                )
                .first()
            )
            if existing is not None:
                return existing.candidate_id

            candidate_id = new_candidate_id()
            extra = {"evidence_pack_id": evidence_pack_id} if evidence_pack_id is not None else {}
            db.add(
                EvolutionCandidate(
                    candidate_id=candidate_id,
                    target_kind=ir.target_kind,
                    target_asset_id=ir.target_asset_id,
                    base_version_id=ir.base_version or None,
                    operation=ir.operation,
                    ir=ir.to_dict(),
                    hypothesis=ir.hypothesis,
                    change_checksum=checksum,
                    evidence_refs=list(evidence_refs),
                    credit_decision=stored_credit,
                    risk_tier=ir.risk_tier,
                    scope=ir.scope,
                    status=DRAFT,
                    proposer=proposer,
                    **extra,
                )
            )
            db.commit()
            return candidate_id
    except Exception as exc:  # noqa: BLE001
        logger.warning("%s persisting candidate failed: %s", log_tag, exc)
        return None


def submit_candidate(
    ir: EvolutionIR,
    *,
    decision: CreditDecision,
    proposer: str,
    label: str,
    entry: Dict[str, Any],
    created_extra: Optional[Dict[str, Any]] = None,
    dry_run: bool = False,
    base_tools: Optional[Sequence[str]] = None,
    allowed_scopes: Optional[Sequence[str]] = None,
) -> List[Dict[str, Any]]:
    """Validate and store one engine candidate; returns its report entry, or nothing when refused."""
    credit = decision.to_dict()
    try:
        validate_ir(
            ir, credit_decision=credit, base_tools=base_tools, allowed_scopes=allowed_scopes
        )
    except InvariantViolation as violation:
        logger.info("[evolution-loop] %s rejected: %s", label, violation.code)
        return []
    if dry_run:
        return [{"dry_run": True, **entry}]
    candidate_id = persist_candidate(
        ir, credit=credit, proposer=proposer, evidence_refs=ir.evidence_refs
    )
    return (
        [{"candidate_id": candidate_id, **entry, **(created_extra or {})}] if candidate_id else []
    )


def cross_user_mining_available() -> bool:
    """Whether fleet-wide mining may run in this edition."""
    try:
        from importlib import import_module

        features = import_module("edition_ee.licensing.features")
        manager = import_module("edition_ee.licensing.manager")
        return bool(manager.license_manager.has(features.Feature.EVOLUTION_CONTROL))
    except Exception:
        return False


def run_async(coro) -> Any:
    """Run one coroutine from the cycle's synchronous body."""
    import asyncio

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    coro.close()
    raise RuntimeError(
        "run_evolution_cycle must not be called from a running event loop; "
        "dispatch it with run_in_executor"
    )
