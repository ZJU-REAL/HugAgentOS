"""Persist candidates and derive their attribution features."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Dict, Iterator, List, Optional, Sequence

from core.evolution.assessment.sop_judge import SopVerdict, adjudicate_sequence_sop
from core.evolution.constants import (
    ASSET_SKILL,
    DRAFT,
    PATTERN_REPEATED_FAILURE,
    PATTERN_SUCCESS_SUBSEQUENCE,
)
from core.evolution.cycle import patterns
from core.evolution.cycle.ordering import OrderingConstraint
from core.evolution.cycle.promotion import PromotionProposal, promote_tool_sequence_to_skill
from core.evolution.evidence import lineage
from core.evolution.evidence.credit import (
    CreditDecision,
    CreditFeatures,
    aggregate_finding,
    confidence_from_evidence,
)
from core.evolution.ir import (
    EvolutionIR,
    InvariantViolation,
    new_candidate_id,
    stable_changes,
    validate_ir,
)
from core.foundation.db.engine import SessionLocal
from core.foundation.db.models.evolution import EvolutionCandidate
from core.memory.llm import close_loop_client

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


@dataclass
class JudgedSequence:
    """A recurring tool sequence that passed the statistical and the semantic gate."""

    proposal: PromotionProposal
    decision: CreditDecision
    verdict: SopVerdict
    supporting: List[Dict[str, Any]]

    @property
    def tools(self) -> List[str]:
        return [str(tool) for tool in self.proposal.payload.get("tool_sequence", [])]

    @property
    def credit(self) -> Dict[str, Any]:
        return {**self.decision.to_dict(), "sop_judge": self.verdict.to_dict()}

    def rules_within(self, constraints: Sequence[OrderingConstraint]) -> List[Dict[str, Any]]:
        """The ordering rules about two tools of this sequence."""
        tools = self.tools
        return [c.to_dict() for c in constraints if c.before in tools and c.after in tools]


def judged_sequences(
    discovered: Sequence[patterns.Pattern],
    views: Sequence[Dict[str, Any]],
    report: Dict[str, Any],
    *,
    min_support: Optional[int] = None,
    observed_in: str = "",
) -> Iterator[JudgedSequence]:
    """The successful sequences among ``discovered`` worth a skill; ``report`` counts the rest."""
    by_id = {str(view.get("episode_id") or ""): view for view in views}
    for pattern in discovered:
        if pattern.kind != PATTERN_SUCCESS_SUBSEQUENCE or not pattern.tool_sequence:
            continue
        decision = sequence_finding(pattern, observed_in=observed_in)
        if not decision.may_produce_candidate:
            report["no_update"] += 1
            continue
        proposal = promote_tool_sequence_to_skill(
            pattern,
            episodes=views,
            min_support=min_support,
            skill_credit=decision.scores.get("skill", 0.0),
            workflow_credit=decision.scores.get("workflow", 0.0),
        )
        if proposal is None:
            continue
        if "proposals" in report:
            report["proposals"] += 1
        episode_ids = [str(e) for e in proposal.payload.get("episode_ids") or []]
        supporting = [by_id[episode_id] for episode_id in episode_ids if episode_id in by_id]
        objectives = [str(view.get("objective") or "") for view in supporting]
        verdict = judge_sequence(pattern, proposal, objectives, report)
        if verdict is not None:
            yield JudgedSequence(proposal, decision, verdict, supporting)


def judge_sequence(
    pattern: patterns.Pattern,
    proposal: PromotionProposal,
    objectives: List[str],
    report: Dict[str, Any],
) -> Optional[SopVerdict]:
    """The model's verdict when it finds the sequence worth a skill; a refusal goes into ``report``."""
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
    decision_id = lineage.record_credit_decision(
        credit, episode_id=(evidence_refs[0] if evidence_refs else "")
    )
    stored_credit = {**credit, "decision_id": decision_id}
    checksum = ir.change_checksum()
    try:
        with SessionLocal() as db:
            filed = (
                db.query(
                    EvolutionCandidate.candidate_id,
                    EvolutionCandidate.operation,
                    EvolutionCandidate.change_checksum,
                    EvolutionCandidate.ir,
                )
                .filter(
                    EvolutionCandidate.target_kind == ir.target_kind,
                    EvolutionCandidate.target_asset_id == ir.target_asset_id,
                    EvolutionCandidate.base_version_id == (ir.base_version or None),
                )
                .order_by(
                    EvolutionCandidate.created_at.asc(), EvolutionCandidate.candidate_id.asc()
                )
                .all()
            )
            for row in filed:
                # Rows filed while the checksum still covered evidence counts are compared
                # by the change they hold.
                if row.change_checksum == checksum or (
                    row.operation == ir.operation
                    and stable_changes((row.ir or {}).get("changes")) == stable_changes(ir.changes)
                ):
                    return row.candidate_id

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
        logger.info("[evolution-loop] %s candidate rejected: %s", ir.target_kind, violation.code)
        return []
    if dry_run:
        return [{"dry_run": True, **entry}]
    candidate_id = persist_candidate(
        ir, credit=credit, proposer=proposer, evidence_refs=ir.evidence_refs
    )
    return (
        [{"candidate_id": candidate_id, **entry, **(created_extra or {})}] if candidate_id else []
    )


def run_async(coro) -> Any:
    """Run one coroutine from the cycle's synchronous body."""

    async def run_and_release() -> Any:
        try:
            return await coro
        finally:
            await close_loop_client()

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(run_and_release())
    coro.close()
    raise RuntimeError(
        "run_evolution_cycle must not be called from a running event loop; "
        "dispatch it with run_in_executor"
    )
