"""The one way a skill candidate comes about: evidence pack, optional written document, checks, record."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from core.evolution.constants import (
    RISK_HIGH,
    STATUS_CREATED,
    STATUS_DRY_RUN,
    STATUS_NOT_WRITTEN,
    STATUS_REJECTED,
)
from core.evolution.cycle.candidates.records import persist_candidate, run_async
from core.evolution.drafting.skill import generate_skill_document
from core.evolution.evidence import lineage
from core.evolution.evidence.pack import (
    EvidencePack,
    build_manifest,
    validate_candidate_structure,
)
from core.evolution.evidence.pack_resolver import resolve_capability_pack
from core.evolution.ir import EvolutionIR, InvariantViolation, Rollback, validate_ir

logger = logging.getLogger(__name__)

_BASE_VERSION = "v0"
_SCOPE = {"level": "workspace"}  # a private skill is filed by cycle/personal instead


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
    tenant_id: str = "default"
    write_document: bool = True


def create_skill_candidate(
    spec: SkillCandidateSpec, *, credit: Dict[str, Any], dry_run: bool = False
) -> Dict[str, Any]:
    """File one candidate; ``status`` says how it went (``STATUS_*``). Blocking."""
    pack = resolve_capability_pack(
        views=spec.views,
        intent_cluster=spec.intent_cluster,
        procedures=spec.procedures,
        ordering_constraints=spec.ordering_constraints,
        scope=_SCOPE,
        tenant_id=spec.tenant_id,
    )
    if spec.tool_sequence and not pack.required_tools:
        pack.required_tools = [str(t) for t in spec.tool_sequence]

    scope_level = _SCOPE["level"]
    manifest = build_manifest(pack, scope_level=scope_level, risk_tier=RISK_HIGH)

    document: Optional[Dict[str, Any]] = None
    draft_info: Dict[str, Any] = {}
    if spec.write_document:
        document, draft = run_async(_write_document(spec))
        draft_info = draft.to_dict()
        if document is None:
            return {"status": STATUS_NOT_WRITTEN, "why_not": draft_info, "pack_id": pack.pack_id}

    document_tools = (
        [str(t) for t in (document.get("allowed_tools") or [])]
        if document
        else [str(t) for t in spec.tool_sequence]
    )
    violations = validate_candidate_structure(
        pack=pack,
        manifest=manifest,
        document_tools=document_tools,
        body=str((document or {}).get("content") or ""),
        scope_level=scope_level,
    )
    if violations:
        logger.info(
            "[skill-engine] candidate %s rejected by structure validation: %s",
            spec.asset_id,
            violations,
        )
        return {
            "status": STATUS_REJECTED,
            "code": "structure_violation",
            "violations": violations,
            "pack_id": pack.pack_id,
        }

    ir = _skill_ir(spec, document, pack, manifest, requested_tools=document_tools)
    try:
        validate_ir(ir, credit_decision=credit, base_tools=document_tools if document else None)
    except InvariantViolation as violation:
        return {"status": STATUS_REJECTED, "code": violation.code, "pack_id": pack.pack_id}

    if dry_run:
        return {"status": STATUS_DRY_RUN, "pack_id": pack.pack_id, "draft": draft_info}

    candidate_id = persist_candidate(
        ir,
        credit=credit,
        proposer=spec.proposer,
        evidence_refs=list(ir.evidence_refs),
        evidence_pack_id=lineage.persist_evidence_pack(pack),
        log_tag="[skill-engine]",
    )
    if not candidate_id:
        return {"status": STATUS_REJECTED, "code": "persist_failed", "pack_id": pack.pack_id}
    return {
        "status": STATUS_CREATED,
        "candidate_id": candidate_id,
        "pack_id": pack.pack_id,
        "pack_hash": pack.content_hash(),
        "attempts": int(draft_info.get("attempts") or 0),
        "manifest": manifest,
    }


def _write_document(spec: SkillCandidateSpec):
    """Have the model write the skill; only the text of a procedure is shown to it."""
    shown = ("rule", "why", "applies_to")
    return generate_skill_document(
        skill_id=spec.asset_id,
        episodes=spec.views,
        ordering_constraints=spec.ordering_constraints,
        procedures=[{key: p.get(key, "") for key in shown} for p in spec.procedures],
        rationale=spec.hypothesis,
    )


def _skill_ir(
    spec: SkillCandidateSpec,
    document: Optional[Dict[str, Any]],
    pack: EvidencePack,
    manifest: Dict[str, Any],
    *,
    requested_tools: List[str],
) -> EvolutionIR:
    """The change envelope: a written document replaces the bare tool sequence."""
    change: Dict[str, Any] = {
        "tool_sequence": [] if document else [str(t) for t in spec.tool_sequence],
        "ordering_constraints": [dict(r) for r in spec.ordering_constraints],
        "manifest": manifest,
    }
    if document is not None:
        change["document"] = document
        change["source_memories"] = [
            {
                "ref": str((p.get("ref") or {}).get("external_id") or ""),
                "user_id": str(p.get("user_id") or ""),
            }
            for p in pack.procedures
            if (p.get("ref") or {}).get("external_id")
        ]
    episode_ids = [str(e.get("episode_id") or "") for e in pack.episodes if e.get("episode_id")]
    return EvolutionIR(
        target_kind="skill",
        target_asset_id=spec.asset_id,
        base_version=_BASE_VERSION,
        operation="new",
        hypothesis=spec.hypothesis,
        changes=[change],
        evidence_refs=episode_ids[:20],
        requested_tools=requested_tools,
        risk_tier=RISK_HIGH,
        scope=dict(_SCOPE),
        rollback=Rollback(
            version_id=_BASE_VERSION, triggers=["success -3pp", "risk_denial_rate +2pp"]
        ),
        evaluation_plan={
            "replay_set": "auto_holdout",
            "primary_metric": "task_success",
            "coverage": {
                "needs_failure_case": bool(pack.failure_recoveries),
                "needs_negative_example": bool(pack.negative_examples),
                "needs_graph_dependency_case": bool(manifest.get("dependencies")),
            },
        },
    )
