"""Retirement and merge findings, filed for the same approval as anything new."""

from __future__ import annotations

import math
from typing import Any, Dict, List

from core.evolution.constants import ACTION_REWRITE, ASSET_SKILL, RISK_MEDIUM
from core.evolution.cycle.candidates import records as candidate_records
from core.evolution.evidence.credit import aggregate_finding, confidence_from_evidence
from core.evolution.ir import EvolutionIR, Rollback


def decremental_candidates(extras: Dict[str, Any], *, dry_run: bool) -> List[Dict[str, Any]]:
    """Retirement and merge findings, as candidates rather than as a list.

    Retiring goes through the same approval path as creating. Removing a
    capability produces no error — only a slow decline — so it is precisely the
    direction that must not be automatic.
    """
    decremental = extras.get("decremental") or {}
    created: List[Dict[str, Any]] = []

    for item in decremental.get("retirements") or []:
        asset_id = str(item.get("asset_id") or "")
        if not asset_id:
            continue
        action = str(item.get("action") or "")
        if action == ACTION_REWRITE:
            # "Opened and ignored" is a content problem. Proposing retirement
            # would remove a capability the model wanted; the fix is a rewrite,
            # and that is a different candidate written from failure evidence.
            created.append({"kind": "needs_rewrite", "asset_id": asset_id, **item})
            continue

        explanation = str(item.get("explanation") or item.get("reason") or "")
        offers = int(item.get("offers", 0) or 0)
        decision = aggregate_finding(
            target=ASSET_SKILL,
            explanation=explanation,
            confidence=confidence_from_evidence(offers, saturates_at=20),
            evidence_count=offers,
        )
        if not decision.may_produce_candidate:
            continue

        ir = EvolutionIR(
            target_kind="skill",
            target_asset_id=asset_id,
            base_version="current",
            operation="deprecate",
            hypothesis=explanation,
            changes=[
                {
                    "retire_reason": item.get("reason"),
                    # Unbounded exposure is an internal sentinel for built-in
                    # skills. Persist null, as the health API does, because
                    # PostgreSQL JSONB rejects Infinity and NaN.
                    "stats": {
                        k: (None if isinstance(v, float) and not math.isfinite(v) else v)
                        for k, v in item.items()
                        if k not in ("asset_id", "explanation")
                    },
                }
            ],
            evidence_refs=[asset_id],
            risk_tier=RISK_MEDIUM,
            scope={"level": "workspace"},
            rollback=Rollback(version_id="current", triggers=["manual"]),
            evaluation_plan={"replay_set": "auto_holdout", "primary_metric": "task_success"},
        )
        created += candidate_records.submit_candidate(
            ir,
            decision=decision,
            proposer="decremental_engine",
            entry={"kind": "retirement", "asset_id": asset_id},
            created_extra={"reason": item.get("reason")},
            dry_run=dry_run,
        )
    return created
