"""Memory reorganisation candidates, from a scan of each contributing user's memories."""

from __future__ import annotations

import hashlib
import logging
from typing import Any, Dict, List

from core.evolution.constants import ASSET_MEMORY, RISK_MEDIUM
from core.evolution.cycle.candidates import records as candidate_records
from core.evolution.cycle.memory_scan import scan_user_memories
from core.evolution.evidence.credit import aggregate_finding, confidence_from_evidence
from core.evolution.ir import EvolutionIR, Rollback

logger = logging.getLogger(__name__)


def memory_scan_findings(views: List[Dict[str, Any]]) -> List[Any]:
    """Scan each contributing user's memory store."""

    retrieved: Dict[str, Dict[str, int]] = {}
    for view in views:
        user_id = str(view.get("user_id") or "")
        if not user_id:
            continue
        bucket = retrieved.setdefault(user_id, {})
        for ref in view.get("memory_refs") or []:
            bucket[str(ref)] = bucket.get(str(ref), 0) + 1

    findings: List[Any] = []
    for user_id, refs in retrieved.items():
        try:
            user_findings = candidate_records.run_async(
                scan_user_memories(user_id, retrieved_refs=refs)
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[evolution-loop] memory scan failed for %s: %s", user_id, exc)
            continue
        findings.extend(user_findings)
    return findings


def memory_candidates(
    extras: Dict[str, Any], views: List[Dict[str, Any]], *, dry_run: bool
) -> List[Dict[str, Any]]:
    """Build one memory reorganisation candidate per user."""
    ops = (extras.get("memory") or {}).get("ops") or []
    if not ops:
        return []

    owner_by_ref: Dict[str, str] = {}
    for view in views:
        user_id = str(view.get("user_id") or "")
        for ref in view.get("memory_refs") or []:
            owner_by_ref.setdefault(str(ref), user_id)

    by_user: Dict[str, List[Any]] = {}
    for op in ops:
        owner = owner_by_ref.get(op.memory_ref, "")
        if owner:
            by_user.setdefault(owner, []).append(op)

    created: List[Dict[str, Any]] = []
    for user_id, user_ops in by_user.items():
        reasons = "；".join(op.reason for op in user_ops[:3])
        decision = aggregate_finding(
            target=ASSET_MEMORY,
            explanation=reasons,
            confidence=confidence_from_evidence(len(user_ops), saturates_at=8),
            evidence_count=len(user_ops),
        )
        if not decision.may_produce_candidate:
            continue

        ir = EvolutionIR(
            target_kind="memory",
            target_asset_id="mem-" + hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:12],
            base_version="current",
            operation="merge" if any(op.operation == "merge" for op in user_ops) else "reweight",
            hypothesis=f"记忆库有 {len(user_ops)} 处需要重组：{reasons}",
            changes=[{"user_id": user_id, "operations": [op.to_dict() for op in user_ops]}],
            evidence_refs=[op.memory_ref for op in user_ops][:20],
            risk_tier=RISK_MEDIUM,
            scope={"level": "user", "user_id": user_id},
            rollback=Rollback(version_id="current", triggers=["user_disable"]),
            evaluation_plan={"replay_set": "personal", "primary_metric": "task_success"},
        )
        created += candidate_records.submit_candidate(
            ir,
            decision=decision,
            proposer="memory_engine",
            entry={"kind": "memory", "user_id": user_id},
            created_extra={"operations": len(user_ops)},
            dry_run=dry_run,
            allowed_scopes=["user", "workspace"],
        )
    return created
