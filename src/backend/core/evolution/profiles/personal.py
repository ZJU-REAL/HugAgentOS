"""Per-user evolution cycle — strictly scoped to one user's own episodes and private skills."""

from __future__ import annotations

import hashlib
import logging
from typing import Any, Dict, List, Optional

from core.db.engine import SessionLocal
from core.evolution import constants as evolution_constants
from core.evolution.constants import ASSET_SKILL, PATTERN_SUCCESS_SUBSEQUENCE, RISK_LOW
from core.evolution.cycle import ordering, patterns, promotion
from core.evolution.evidence.credit import aggregate_finding, confidence_from_evidence
from core.evolution.ir import EvolutionIR, InvariantViolation, Rollback, validate_ir

logger = logging.getLogger(__name__)

PERSONAL_MIN_SUPPORT = 3


def load_personal_episodes(user_id: str, *, limit: int = 300) -> List[Dict[str, Any]]:
    """Load this user's episodes, flattened for pattern mining."""
    from core.db.models.evolution import EvolutionEpisode, EvolutionTraceEvent
    from core.evolution.cycle.episode_views import view_for as _view_for

    if not user_id:
        return []
    try:
        with SessionLocal() as db:
            episodes = (
                db.query(EvolutionEpisode)
                .filter(EvolutionEpisode.user_id == user_id)
                .order_by(EvolutionEpisode.created_at.desc())
                .limit(limit)
                .all()
            )
            if not episodes:
                return []
            events = (
                db.query(EvolutionTraceEvent)
                .filter(EvolutionTraceEvent.episode_id.in_([e.episode_id for e in episodes]))
                .order_by(EvolutionTraceEvent.seq.asc())
                .all()
            )
            by_episode: Dict[str, List[Any]] = {}
            for ev in events:
                by_episode.setdefault(ev.episode_id, []).append(ev)
            return [_view_for(ep, by_episode.get(ep.episode_id, [])) for ep in episodes]
    except Exception as exc:
        logger.warning("[personal-evo] loading episodes failed for %s: %s", user_id, exc)
        return []


def _discover(views: List[Dict[str, Any]]) -> List[patterns.Pattern]:
    original = evolution_constants.MIN_SUPPORT
    try:
        evolution_constants.MIN_SUPPORT = PERSONAL_MIN_SUPPORT
        return patterns.discover_patterns(views)
    finally:
        evolution_constants.MIN_SUPPORT = original


def run_personal_cycle(user_id: str, *, limit: int = 300, dry_run: bool = False) -> Dict[str, Any]:
    """Run one background evolution pass over a single user's evidence; never raises."""
    from core.evolution.assessment.sop_judge import adjudicate_sequence_sop
    from core.evolution.cycle.candidate_records import persist_candidate as _persist_candidate, run_async as _run_async
    from core.evolution.cycle.readiness import check_readiness
    from core.evolution.profiles.prefs import resolve_prefs

    report: Dict[str, Any] = {
        "user_id": user_id, "episodes": 0, "patterns": 0,
        "candidates": [], "rejected": [], "no_update": 0, "scope": "personal",
    }
    readiness = check_readiness()
    report["readiness"] = readiness.to_dict()
    if not readiness.ready:
        report["skipped"] = "not_ready"
        return report

    prefs = resolve_prefs(user_id)
    if not prefs.get("enabled", False):
        report["skipped"] = "evolution_disabled_for_user"
        return report

    views = load_personal_episodes(user_id, limit=limit)
    report["episodes"] = len(views)
    if not views:
        return report

    discovered = _discover(views)
    report["patterns"] = len(discovered)
    constraints = ordering.extract_ordering_constraints(views, min_support=PERSONAL_MIN_SUPPORT, min_contexts=1)
    report["ordering_constraints"] = [c.to_dict() for c in constraints]
    known_concepts = _known_concepts(prefs)

    for pattern in discovered:
        if pattern.kind != PATTERN_SUCCESS_SUBSEQUENCE or not pattern.tool_sequence:
            continue
        decision = aggregate_finding(
            target=ASSET_SKILL,
            explanation=f"{pattern.support} 个成功 Episode 复现同一 {len(pattern.tool_sequence)} 步工具序列（成功率 {pattern.success_rate:.0%}），观察自本人历史会话",
            confidence=confidence_from_evidence(pattern.support, saturates_at=10),
            evidence_count=pattern.support,
        )
        if not decision.may_produce_candidate:
            report["no_update"] += 1
            continue
        proposal = promotion.promote_tool_sequence_to_skill(
            pattern, episodes=views, min_support=PERSONAL_MIN_SUPPORT,
            skill_credit=decision.scores.get("skill", 0.0),
            workflow_credit=decision.scores.get("workflow", 0.0),
        )
        if proposal is None:
            continue

        covered = {str(e) for e in (proposal.payload.get("episode_ids") or [])}
        tool_seq = proposal.payload.get("tool_sequence", [])
        verdict = _run_async(adjudicate_sequence_sop(
            representative=str(proposal.payload.get("intent") or ""),
            objectives=[str(v.get("objective") or "") for v in views if str(v.get("episode_id") or "") in covered],
            tool_sequence=[str(t) for t in tool_seq],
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

        asset_id = "u" + hashlib.sha256(f"{user_id}|{proposal.signature}".encode("utf-8")).hexdigest()[:12]
        ir = EvolutionIR(
            target_kind="skill", target_asset_id=asset_id, base_version="v0", operation="new",
            hypothesis=proposal.rationale,
            changes=[{
                "tool_sequence": tool_seq,
                "ordering_constraints": [c.to_dict() for c in constraints if c.before in tool_seq and c.after in tool_seq],
            }],
            evidence_refs=proposal.payload.get("episode_ids", []),
            risk_tier=RISK_LOW, scope={"level": "user", "user_id": user_id},
            rollback=Rollback(version_id="v0", triggers=["user_disable"]),
            evaluation_plan={"replay_set": "personal", "primary_metric": "task_success"},
        )
        stored_credit = {**decision.to_dict(), "sop_judge": verdict.to_dict()}
        try:
            validate_ir(ir, credit_decision=stored_credit, allowed_scopes=["user", "workspace"], known_concepts=known_concepts)
        except InvariantViolation as violation:
            report["rejected"].append({"signature": proposal.signature, "code": violation.code})
            continue
        if dry_run:
            report["candidates"].append({"dry_run": True, "signature": proposal.signature})
            continue
        if candidate_id := _persist_candidate(
            ir, credit=stored_credit, proposer=f"personal:{user_id}",
            evidence_refs=proposal.payload.get("episode_ids", []),
        ):
            report["candidates"].append({"candidate_id": candidate_id, "signature": proposal.signature})

    report.update(_personal_other_engines(user_id, views, dry_run=dry_run))
    logger.info("[personal-evo] user=%s episodes=%d patterns=%d candidates=%d", user_id, report["episodes"], report["patterns"], len(report["candidates"]))
    return report


def _personal_other_engines(user_id: str, views: List[Dict[str, Any]], *, dry_run: bool) -> Dict[str, Any]:
    from core.evolution.cycle.composition_candidates import decremental_candidates as _decremental_candidates
    from core.evolution.cycle.cycle_extras import run_extras
    from core.evolution.cycle.memory_candidates import (
        intent_skill_candidates as _intent_skill_candidates,
        memory_candidates as _memory_candidates,
        memory_scan_findings as _memory_scan_findings,
    )

    extras = run_extras(views, scan_findings=_memory_scan_findings(views))
    produced: List[Dict[str, Any]] = []
    for name, fn in (
        ("memory", lambda: _memory_candidates(extras, views, dry_run=dry_run)),
        ("intent", lambda: _intent_skill_candidates(extras, views, dry_run=dry_run)),
        ("decremental", lambda: _decremental_candidates(extras, dry_run=dry_run)),
    ):
        try:
            produced.extend(fn())
        except Exception as exc:  # noqa: BLE001
            logger.warning("[personal-evo] %s engine failed for %s: %s", name, user_id, exc)
            produced.append({"kind": name, "error": str(exc)})
    memory_report = dict(extras.get("memory") or {})
    memory_report.pop("ops", None)
    extras["memory"] = memory_report
    return {"extras": extras, "engine_candidates": produced}


def _known_concepts(prefs: Dict[str, Any]) -> Optional[List[str]]:
    mode = prefs.get("ontology_mode") or "none"
    if mode == "none":
        return None
    try:
        from core.db.models import OntologyPack, OntologyPackVersion

        with SessionLocal() as db:
            query = db.query(OntologyPack).filter(OntologyPack.active_version_id.isnot(None))
            if mode == "specific":
                if not (pack_id := prefs.get("ontology_pack_id") or ""):
                    return None
                query = query.filter(OntologyPack.pack_id == pack_id)
            version_ids = [p.active_version_id for p in query.all()]
            if not version_ids:
                return None
            concepts = [
                str(name)
                for ver in db.query(OntologyPackVersion).filter(OntologyPackVersion.version_id.in_(version_ids)).all()
                if isinstance(content := (getattr(ver, "content", None) or {}), dict)
                for item in (content.get("concepts") or [])
                if (name := (item.get("name") if isinstance(item, dict) else item))
            ]
            return concepts or None
    except Exception as exc:
        logger.debug("[personal-evo] concept lookup failed: %s", exc)
        return None
