"""Per-user evolution cycle — strictly scoped to one user's own episodes and private skills."""

from __future__ import annotations

import hashlib
import logging
from typing import Any, Dict, List, Optional

from core.evolution.assessment.similarity import shared_embeddings
from core.evolution.constants import ONTOLOGY_NONE, ONTOLOGY_SPECIFIC, RISK_LOW
from core.evolution.cycle import engines, ordering, patterns
from core.evolution.cycle.candidates import records as candidate_records
from core.evolution.cycle.episode_views import episode_rows, views_for_episodes
from core.evolution.cycle.readiness import check_readiness
from core.evolution.edition import active_ontology_contents
from core.evolution.ir import EvolutionIR, InvariantViolation, Rollback, validate_ir
from core.evolution.prefs import resolve_prefs
from core.foundation.db.engine import SessionLocal
from core.foundation.db.models.evolution import EvolutionEpisode

logger = logging.getLogger(__name__)

_MIN_SUPPORT = 3


def load_personal_episodes(user_id: str, *, limit: int = 300) -> List[Dict[str, Any]]:
    """Load this user's episodes, flattened for pattern mining."""

    if not user_id:
        return []
    try:
        with SessionLocal() as db:
            episodes = (
                episode_rows(db)
                .filter(EvolutionEpisode.user_id == user_id)
                .order_by(EvolutionEpisode.created_at.desc())
                .limit(limit)
                .all()
            )
            return views_for_episodes(db, episodes)
    except Exception as exc:
        logger.warning("[personal-evo] loading episodes failed for %s: %s", user_id, exc)
        return []


def run_personal_cycle(user_id: str, *, limit: int = 300, dry_run: bool = False) -> Dict[str, Any]:
    """Run one background evolution pass over a single user's evidence; never raises."""

    report: Dict[str, Any] = {
        "user_id": user_id,
        "episodes": 0,
        "patterns": 0,
        "candidates": [],
        "rejected": [],
        "no_update": 0,
        "scope": "personal",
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

    with shared_embeddings():
        _personal_skills(user_id, views, _known_concepts(prefs), report, dry_run=dry_run)
        report.update(engines.run_personal_engines(user_id, views, dry_run=dry_run))
    logger.info(
        "[personal-evo] user=%s episodes=%d patterns=%d candidates=%d",
        user_id,
        report["episodes"],
        report["patterns"],
        len(report["candidates"]),
    )
    return report


def _personal_skills(
    user_id: str,
    views: List[Dict[str, Any]],
    known_concepts: Optional[List[str]],
    report: Dict[str, Any],
    *,
    dry_run: bool,
) -> None:
    """A private skill candidate for each of the user's own recurring sequences worth one."""
    discovered = patterns.discover_patterns(views, min_support=_MIN_SUPPORT)
    report["patterns"] = len(discovered)
    constraints = ordering.extract_ordering_constraints(
        views, min_support=_MIN_SUPPORT, min_contexts=1
    )
    report["ordering_constraints"] = [c.to_dict() for c in constraints]

    for judged in candidate_records.judged_sequences(
        discovered, views, report, min_support=_MIN_SUPPORT, observed_in="，观察自本人历史会话"
    ):
        signature = judged.proposal.signature
        digest = hashlib.sha256(f"{user_id}|{signature}".encode("utf-8")).hexdigest()
        ir = EvolutionIR(
            target_kind="skill",
            target_asset_id="u" + digest[:12],
            base_version="v0",
            operation="new",
            hypothesis=judged.proposal.rationale,
            changes=[
                {
                    "tool_sequence": judged.tools,
                    "ordering_constraints": judged.rules_within(constraints),
                }
            ],
            evidence_refs=judged.proposal.payload.get("episode_ids", []),
            risk_tier=RISK_LOW,
            scope={"level": "user", "user_id": user_id},
            rollback=Rollback(version_id="v0", triggers=["user_disable"]),
            evaluation_plan={"replay_set": "personal", "primary_metric": "task_success"},
        )
        try:
            validate_ir(
                ir,
                credit_decision=judged.credit,
                allowed_scopes=["user", "workspace"],
                known_concepts=known_concepts,
            )
        except InvariantViolation as violation:
            report["rejected"].append({"signature": signature, "code": violation.code})
            continue
        if dry_run:
            report["candidates"].append({"dry_run": True, "signature": signature})
            continue
        if candidate_id := candidate_records.persist_candidate(
            ir,
            credit=judged.credit,
            proposer=f"personal:{user_id}",
            evidence_refs=ir.evidence_refs,
        ):
            report["candidates"].append({"candidate_id": candidate_id, "signature": signature})


def _known_concepts(prefs: Dict[str, Any]) -> Optional[List[str]]:
    """The concepts a candidate may refer to; None when it is not checked against a domain pack."""
    mode, pack_id = prefs["ontology_mode"], prefs.get("ontology_pack_id") or ""
    if mode == ONTOLOGY_NONE or (mode == ONTOLOGY_SPECIFIC and not pack_id):
        return None
    try:
        contents = active_ontology_contents(pack_id if mode == ONTOLOGY_SPECIFIC else "")
    except Exception as exc:
        logger.debug("[personal-evo] concept lookup failed: %s", exc)
        return None
    concepts = (concept for content in contents for concept in content.get("concepts") or [])
    names = (c.get("name") if isinstance(c, dict) else c for c in concepts)
    return [str(name) for name in names if name] or None
