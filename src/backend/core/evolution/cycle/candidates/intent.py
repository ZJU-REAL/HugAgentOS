"""Skill candidates for requests that recur while their handling never settled."""

from __future__ import annotations

import logging
from typing import Any, Dict, List

from core.evolution.constants import (
    ASSET_SKILL,
    STATUS_CREATED,
    STATUS_DRY_RUN,
    STATUS_NOT_WRITTEN,
    STATUS_REJECTED,
)
from core.evolution.cycle.candidates.records import run_async
from core.evolution.cycle.candidates.skill import SkillCandidateSpec, create_skill_candidate
from core.evolution.cycle.memory_scan import procedural_records, to_records
from core.evolution.evidence.credit import aggregate_finding, confidence_from_evidence
from core.memory.constants import LAYER_FACT
from core.memory.recall.ref_shadow import build_ref_id
from core.memory.vector.entries import get_all_memories

logger = logging.getLogger(__name__)


def intent_skill_candidates(
    extras: Dict[str, Any], views: List[Dict[str, Any]], *, dry_run: bool
) -> List[Dict[str, Any]]:
    """Compile recurring intents through the unified skill candidate engine."""

    findings = [
        f
        for f in (extras.get("intent") or {}).get("findings", [])
        if f.get("action") == "skill_candidate"
    ]
    if not findings:
        return []

    by_episode = {str(v.get("episode_id") or ""): v for v in views}
    created: List[Dict[str, Any]] = []
    stores: Dict[str, List[Any]] = (
        {}
    )  # each user's procedures are read once, however many intents they share

    for finding in findings:
        cluster = finding.get("cluster") or {}
        episode_ids = [str(e) for e in (cluster.get("episode_ids") or [])]
        episodes = [by_episode[e] for e in episode_ids if e in by_episode]
        if not episodes:
            continue

        reason = str(finding.get("reason") or "")
        decision = aggregate_finding(
            target=ASSET_SKILL,
            explanation=reason,
            confidence=confidence_from_evidence(len(episode_ids), saturates_at=10),
            evidence_count=len(episode_ids),
        )
        if not decision.may_produce_candidate:
            continue

        asset_id = str(finding.get("asset_id") or "")
        spec = SkillCandidateSpec(
            asset_id=asset_id,
            proposer="intent_engine",
            hypothesis=reason,
            views=episodes,
            intent_cluster=cluster,
            procedures=procedures_for_cluster(cluster, views, stores),
            tenant_id=str(episodes[0].get("tenant_id") or "default"),
        )
        outcome = create_skill_candidate(spec, credit=decision.to_dict(), dry_run=dry_run)
        status = outcome.get("status")
        if status == STATUS_NOT_WRITTEN:
            created.append(
                {
                    "kind": "recurring_intent",
                    "asset_id": asset_id,
                    "written": False,
                    "why_not": outcome.get("why_not") or {},
                }
            )
        elif status == STATUS_REJECTED:
            logger.info(
                "[evolution-loop] intent candidate rejected: %s %s",
                outcome.get("code"),
                outcome.get("violations") or "",
            )
        elif status == STATUS_DRY_RUN:
            created.append({"dry_run": True, "kind": "recurring_intent", "asset_id": asset_id})
        elif status == STATUS_CREATED:
            created.append(
                {
                    "candidate_id": outcome["candidate_id"],
                    "kind": "recurring_intent",
                    "asset_id": asset_id,
                    "written": True,
                    "attempts": outcome.get("attempts", 0),
                    "evidence_pack_id": outcome.get("pack_id", ""),
                }
            )
    return created


def procedures_for_cluster(
    cluster: Dict[str, Any],
    views: List[Dict[str, Any]],
    stores: Dict[str, List[Any]],
) -> List[Dict[str, str]]:
    """Procedural memories retrieved during this intent's episodes; ``stores`` keeps what was read per user."""

    wanted = {str(ref) for ref in (cluster.get("memory_refs") or [])}
    if not wanted:
        return []

    episode_ids = {str(e) for e in (cluster.get("episode_ids") or [])}
    users = {
        str(v.get("user_id") or "")
        for v in views
        if str(v.get("episode_id") or "") in episode_ids and v.get("user_id")
    }

    procedures: List[Dict[str, str]] = []
    for user_id in users:
        try:
            if user_id not in stores:
                raw = run_async(get_all_memories(user_id, top_k=500))
                stores[user_id] = procedural_records(to_records(raw))
        except Exception as exc:  # noqa: BLE001
            logger.debug("[evolution-loop] procedure lookup failed for %s: %s", user_id, exc)
            continue
        for record in stores[user_id]:
            ref = build_ref_id(
                layer=LAYER_FACT,
                user_id=user_id,
                workspace_id=record.workspace_id,
                content_hash=record.content_hash,
            )
            if ref in wanted:
                procedures.append(
                    {
                        "ref": ref,
                        "user_id": user_id,
                        "rule": record.content,
                        "why": record.why,
                        "applies_to": record.applies_to,
                    }
                )
    return procedures
