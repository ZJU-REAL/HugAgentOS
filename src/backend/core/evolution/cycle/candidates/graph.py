"""L3 graph evolution candidates."""

from __future__ import annotations

import hashlib
import logging
from typing import Any, Dict, List

from core.evolution.constants import ASSET_MEMORY, RISK_MEDIUM
from core.evolution.cycle.candidates import records as candidate_records
from core.evolution.cycle.graph_scan import apply_graph_ops, scan_graph_relations
from core.evolution.evidence.credit import aggregate_finding, confidence_from_evidence
from core.evolution.ir import EvolutionIR, Rollback
from core.foundation.config.settings import settings
from core.memory.graph import store as graph_store

logger = logging.getLogger(__name__)


def _observed_relations(views: List[Dict[str, Any]]) -> Dict[str, Dict[str, int]]:
    """How often each user's turns used each relation."""
    observed: Dict[str, Dict[str, int]] = {}
    for view in views:
        user_id = str(view.get("user_id") or "")
        if not user_id:
            continue
        counts = observed.setdefault(user_id, {})
        for relation in view.get("graph_relations") or []:
            relation_id = str(relation.get("relation_id") or "")
            if relation_id:
                counts[relation_id] = counts.get(relation_id, 0) + 1
    return observed


def graph_evolution_candidates(
    views: List[Dict[str, Any]], *, dry_run: bool
) -> List[Dict[str, Any]]:
    """L3 的演进：强化/降权自动执行，语义变更走人工候选。

    Per user, because the graph is per user scope: a contradiction between two
    people's graphs is not a contradiction at all.
    """
    if not (settings.memory.enabled and settings.memory.graph_enabled):
        return []

    created: List[Dict[str, Any]] = []
    for user_id, observed in _observed_relations(views).items():
        try:
            relations = candidate_records.run_async(
                graph_store.list_graph_relations(user_id, limit=200)
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("[evolution-loop] graph listing failed for %s: %s", user_id, exc)
            continue
        ops = scan_graph_relations(relations or [], observed_relation_ids=observed)
        if not ops:
            continue
        if dry_run:
            created.append({"dry_run": True, "kind": "graph", "user_id": user_id, "ops": len(ops)})
            continue

        outcome = apply_graph_ops(ops, scope_user_id=user_id)
        created.append(
            {
                "kind": "graph",
                "user_id": user_id,
                "auto_applied": len(outcome["applied"]),
                "manual_proposed": len(outcome["manual"]),
                **_propose_manual_ops(user_id, outcome["manual"]),
            }
        )
    return created


def _propose_manual_ops(user_id: str, manual: List[Dict[str, Any]]) -> Dict[str, Any]:
    """File the changes only a person may decide; ``{"candidate_id"}`` when that made a candidate."""
    if not manual:
        return {}
    reasons = "；".join(str(op.get("reason") or "") for op in manual[:3])
    decision = aggregate_finding(
        target=ASSET_MEMORY,
        explanation=reasons,
        confidence=confidence_from_evidence(len(manual), saturates_at=6),
        evidence_count=len(manual),
    )
    if not decision.may_produce_candidate:
        return {}
    ir = EvolutionIR(
        target_kind="memory",
        target_asset_id="graph-" + hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:12],
        base_version="current",
        operation="update",
        hypothesis=f"图谱有 {len(manual)} 处语义变更需要人工裁决：{reasons}",
        changes=[{"user_id": user_id, "graph_ops": manual}],
        evidence_refs=[str(op["relation_id"]) for op in manual if op.get("relation_id")][:20],
        risk_tier=RISK_MEDIUM,
        scope={"level": "user", "user_id": user_id},
        rollback=Rollback(version_id="current", triggers=["manual"]),
        evaluation_plan={"replay_set": "personal", "primary_metric": "task_success"},
    )
    submitted = candidate_records.submit_candidate(
        ir,
        decision=decision,
        proposer="graph_engine",
        entry={},
        allowed_scopes=["user", "workspace"],
    )
    return submitted[0] if submitted else {}
