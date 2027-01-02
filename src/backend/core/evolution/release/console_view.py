"""Console serialisation for evolution objects.

Pure projection: no auth, no FastAPI, no database session. It lives outside the route
module because importing that pulls in ``api.app``, which registers the routes, so
tests and the worker could not share these serialisers without the web layer.
"""

from typing import Any, Dict

from core.foundation.db.models.evolution import (
    EvolutionCandidate,
    EvolutionEpisode,
    EvolutionRelease,
)


def episode_to_dict(row: EvolutionEpisode) -> Dict[str, Any]:
    return {
        "episode_id": row.episode_id,
        "run_id": row.run_id,
        "chat_id": row.chat_id,
        "task_type": row.task_type,
        "objective_preview": row.objective_preview,
        "asset_bundle_id": row.asset_bundle_id,
        # Surfaced so the console can explain why replay is unavailable rather
        # than showing a button that always fails.
        "bundle_partial": bool(row.bundle_partial),
        "backfilled": bool(row.backfilled),
        "replay_eligible": bool(
            row.asset_bundle_id and not row.bundle_partial and not row.backfilled
        ),
        "quality_score": row.quality_score,
        "cost_usd": row.cost_usd,
        "risk_result": row.risk_result,
        "event_count": row.event_count,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def candidate_to_dict(row: EvolutionCandidate, *, full: bool = False) -> Dict[str, Any]:
    credit = row.credit_decision or {}
    payload = {
        "candidate_id": row.candidate_id,
        "target_kind": row.target_kind,
        "target_asset_id": row.target_asset_id,
        "operation": row.operation,
        "status": row.status,
        "risk_tier": row.risk_tier,
        # The hypothesis wins over the attribution explanation: it says what was
        # observed, while attribution names a category shared by every candidate
        # with the same target (still available in ``attributed_to``).
        "why": row.hypothesis or credit.get("explanation"),
        "attributed_to": credit.get("selected"),
        "confidence": credit.get("confidence"),
        "proposer": row.proposer,
        "approved_by": row.approved_by,
        "evidence_count": len(row.evidence_refs or []),
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }
    if full:
        payload.update(
            {
                "hypothesis": row.hypothesis,
                "credit_decision": credit,
                "evidence_refs": row.evidence_refs or [],
                "scope": row.scope or {},
                "reject_reason": row.reject_reason,
                "ir": row.ir,
            }
        )
    return payload


def release_to_dict(row: EvolutionRelease) -> Dict[str, Any]:
    return {
        "release_id": row.release_id,
        "candidate_id": row.candidate_id,
        "target_kind": row.target_kind,
        "target_asset_id": row.target_asset_id,
        "stage": row.stage,
        "traffic_percent": row.traffic_percent,
        "guardrails": row.guardrails or {},
        # Recorded at promotion time so the board can always show where a
        # rollback would land, before anything goes wrong.
        "rollback_version_id": row.rollback_version_id,
        "rollback_kind": row.rollback_kind,
        "rollback_reason": row.rollback_reason,
        "approved_by": row.approved_by,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }
