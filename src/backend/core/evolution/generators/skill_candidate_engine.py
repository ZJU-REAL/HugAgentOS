"""统一技能候选引擎 — 所有技能候选的唯一生产入口（P2/P3）."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from core.evolution.constants import (
    RISK_HIGH,
    STATUS_CREATED,
    STATUS_DRY_RUN,
    STATUS_NOT_WRITTEN,
    STATUS_REJECTED,
)
from core.evolution.cycle.candidate_records import persist_candidate
from core.evolution.evidence.evidence_contract import (
    CapabilityEvidencePackV2,
    build_manifest,
    validate_candidate_structure,
)
from core.evolution.evidence.evidence_resolver import resolve_capability_pack
from core.evolution.generators import skill_gen
from core.evolution.ir import EvolutionIR, InvariantViolation, Rollback, validate_ir

logger = logging.getLogger(__name__)


@dataclass
class SkillCandidateSpec:
    """One skill candidate, described by its evidence rather than its shape."""

    asset_id: str
    proposer: str
    hypothesis: str
    views: List[Dict[str, Any]] = field(default_factory=list)
    intent_cluster: Dict[str, Any] = field(default_factory=dict)
    procedures: List[Dict[str, Any]] = field(default_factory=list)
    tool_sequence: List[str] = field(default_factory=list)
    ordering_constraints: List[Dict[str, Any]] = field(default_factory=list)
    operation: str = "new"
    base_version: str = "v0"
    risk_tier: str = RISK_HIGH
    scope: Dict[str, str] = field(default_factory=lambda: {"level": "workspace"})
    tenant_id: str = "default"
    write_document: bool = True
    rollback_triggers: List[str] = field(default_factory=lambda: ["success -3pp", "risk_denial_rate +2pp"])


def create_skill_candidate(
    spec: SkillCandidateSpec,
    *,
    credit: Dict[str, Any],
    dry_run: bool = False,
    run_async: Optional[Callable[[Any], Any]] = None,
) -> Dict[str, Any]:
    """Compile one skill candidate through the unified chain."""
    pack = resolve_capability_pack(
        views=spec.views, intent_cluster=spec.intent_cluster, procedures=spec.procedures,
        ordering_constraints=spec.ordering_constraints, scope=spec.scope, tenant_id=spec.tenant_id,
    )
    if spec.tool_sequence and not pack.required_tools:
        pack.required_tools = [str(t) for t in spec.tool_sequence]

    scope_level = str(spec.scope.get("level") or "workspace")
    manifest = build_manifest(pack, scope_level=scope_level, risk_tier=spec.risk_tier)

    document: Optional[Dict[str, Any]] = None
    draft_info: Dict[str, Any] = {}
    if spec.write_document:
        if run_async is None:
            return {"status": STATUS_REJECTED, "code": "no_async_runner"}
        document, draft = run_async(
            skill_gen.generate_skill_document(
                skill_id=spec.asset_id, episodes=spec.views,
                ordering_constraints=spec.ordering_constraints,
                procedures=[
                    {"rule": p.get("rule", ""), "why": p.get("why", ""), "applies_to": p.get("applies_to", "")}
                    for p in spec.procedures
                ],
                rationale=spec.hypothesis,
            )
        )
        draft_info = draft.to_dict()
        if document is None:
            return {"status": STATUS_NOT_WRITTEN, "why_not": draft_info, "pack_id": pack.pack_id}

    document_tools = [str(t) for t in (document.get("allowed_tools") or [])] if document else [str(t) for t in spec.tool_sequence]
    violations = validate_candidate_structure(
        pack=pack, manifest=manifest, document_tools=document_tools,
        body=str((document or {}).get("content") or ""), scope_level=scope_level,
    )
    if violations:
        logger.info("[skill-engine] candidate %s rejected by structure validation: %s", spec.asset_id, violations)
        return {"status": STATUS_REJECTED, "code": "structure_violation", "violations": violations, "pack_id": pack.pack_id}

    change: Dict[str, Any] = {
        "tool_sequence": [] if document else [str(t) for t in spec.tool_sequence],
        "ordering_constraints": [dict(r) for r in spec.ordering_constraints],
        "manifest": manifest,
    }
    if document is not None:
        change["document"] = document
        change["source_memories"] = [
            {"ref": str((p.get("ref") or {}).get("external_id") or ""), "user_id": str(p.get("user_id") or "")}
            for p in pack.procedures if (p.get("ref") or {}).get("external_id")
        ]

    episode_ids = [str(e.get("episode_id") or "") for e in pack.episodes if e.get("episode_id")]
    ir = EvolutionIR(
        target_kind="skill", target_asset_id=spec.asset_id, base_version=spec.base_version,
        operation=spec.operation, hypothesis=spec.hypothesis, changes=[change],
        evidence_refs=episode_ids[:20], requested_tools=document_tools,
        risk_tier=spec.risk_tier, scope=dict(spec.scope),
        rollback=Rollback(version_id=spec.base_version, triggers=list(spec.rollback_triggers)),
        evaluation_plan={
            "replay_set": "auto_holdout", "primary_metric": "task_success",
            "coverage": {
                "needs_failure_case": bool(pack.failure_recoveries),
                "needs_negative_example": bool(pack.negative_examples),
                "needs_graph_dependency_case": bool(manifest.get("dependencies")),
            },
        },
    )
    try:
        validate_ir(ir, credit_decision=credit, base_tools=document_tools if document else None)
    except InvariantViolation as violation:
        return {"status": STATUS_REJECTED, "code": violation.code, "pack_id": pack.pack_id}

    if dry_run:
        return {"status": STATUS_DRY_RUN, "pack_id": pack.pack_id, "draft": draft_info}

    candidate_id = _persist(ir, pack=pack, credit=credit, proposer=spec.proposer)
    if not candidate_id:
        return {"status": STATUS_REJECTED, "code": "persist_failed", "pack_id": pack.pack_id}
    return {
        "status": STATUS_CREATED, "candidate_id": candidate_id, "pack_id": pack.pack_id,
        "pack_hash": pack.content_hash(), "attempts": int(draft_info.get("attempts") or 0), "manifest": manifest,
    }


def _persist(
    ir: EvolutionIR, *, pack: CapabilityEvidencePackV2, credit: Dict[str, Any], proposer: str,
) -> Optional[str]:
    """Candidate + pack + credit decision, delegating row upsert to ``persist_candidate``."""
    from core.evolution.evidence import lineage

    pack_outcome = lineage.persist_evidence_pack(pack)
    return persist_candidate(
        ir, credit=credit, proposer=proposer, evidence_refs=list(ir.evidence_refs),
        evidence_pack_id=pack_outcome.get("pack_id") or None, log_tag="[skill-engine]",
    )
