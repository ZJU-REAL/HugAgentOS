"""Skill usage, canary uplift and exposure measured from episode evidence."""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

MIN_UPLIFT_SAMPLES = 10

logger = logging.getLogger(__name__)


def _ensure_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def is_after(created_at: Any, activated_at: Any) -> bool:
    if created_at is None or activated_at is None:
        return False
    return _ensure_utc(created_at) >= _ensure_utc(activated_at)


def recent_activations() -> List[Any]:
    """Return ``(asset_id, activated_at, related_task_types)`` for live releases."""
    try:
        from core.db.engine import SessionLocal
        from core.db.models.evolution import EvolutionRelease
        from core.evolution.constants import ACTIVE, CANARY

        with SessionLocal() as db:
            rows = (
                db.query(EvolutionRelease)
                .filter(EvolutionRelease.stage.in_([ACTIVE, CANARY]))
                .order_by(EvolutionRelease.created_at.desc())
                .limit(20)
                .all()
            )
        return [
            (str(row.target_asset_id), row.created_at, [str(t) for t in ((row.scope_filter or {}).get("task_types") or [])])
            for row in rows
            if row.created_at is not None
        ]
    except Exception as exc:  # noqa: BLE001
        logger.debug("[cycle-extras] activation ledger unavailable: %s", exc)
        return []


def declared_tools_for(skill_ids: Sequence[str]) -> Dict[str, List[str]]:
    """Return each skill's declared allowed_tools."""
    try:
        from core.capabilities.skills.loader_factory import get_skill_loader

        metadata = get_skill_loader().load_all_metadata()
    except Exception as exc:  # noqa: BLE001
        logger.info("[cycle-extras] skill metadata unavailable, overlap skipped: %s", exc)
        return {}
    tools: Dict[str, List[str]] = {}
    for skill_id in skill_ids:
        meta = metadata.get(skill_id)
        declared = list(getattr(meta, "allowed_tools", None) or []) if meta else []
        if declared:
            tools[skill_id] = [str(t) for t in declared]
    return tools


def skill_usage_from_views(views: Sequence[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Compute per-skill offers, opens, success rate, follow-through, exposure, and canary uplift."""
    stats: Dict[str, Dict[str, Any]] = {}

    def bucket(skill_id: str) -> Dict[str, Any]:
        return stats.setdefault(
            str(skill_id),
            {
                "offers": 0,
                "opens": 0,
                "opens_succeeded": 0,
                "opens_followed_through": 0,
                "opens_measurable": 0,
                "exposure_days": 0.0,
            },
        )

    opened_ids = sorted({
        str(opened.get("skill_id") or "")
        for view in views
        for opened in (view.get("skills_opened") or [])
        if opened.get("skill_id")
    })
    declared_by_skill = declared_tools_for(opened_ids)

    for view in views:
        for skill_id in view.get("skill_sequence") or []:
            bucket(skill_id)["offers"] += 1

        succeeded = view.get("verdict") == "success"
        for opened in view.get("skills_opened") or []:
            skill_id = str(opened.get("skill_id") or "")
            if not skill_id:
                continue
            entry = bucket(skill_id)
            entry["opens"] += 1
            if succeeded:
                entry["opens_succeeded"] += 1

            declared = {str(t) for t in (declared_by_skill.get(skill_id) or [])}
            after = [str(t) for t in (opened.get("tools_after_open") or [])]
            if not declared or not after:
                continue
            entry["opens_measurable"] += 1
            if any(tool in declared for tool in after):
                entry["opens_followed_through"] += 1

    uplift_by_skill = uplift_from_canary(views)
    for skill_id, entry in stats.items():
        opens, measurable = entry["opens"], entry["opens_measurable"]
        entry["success_rate"] = entry["opens_succeeded"] / opens if opens else 0.0
        entry["follow_through"] = entry["opens_followed_through"] / measurable if measurable else None
        entry["exposure_days"] = exposure_days(skill_id)
        entry["uplift"] = uplift_by_skill.get(skill_id)
    return stats


def canary_releases() -> List[Tuple[str, str, int, Any]]:
    """Return ``(asset_id, release_id, traffic_percent, started_at)`` for live canaries."""
    from core.evolution.constants import CANARY

    try:
        from core.db.engine import SessionLocal
        from core.db.models.evolution import EvolutionRelease

        with SessionLocal() as db:
            rows = (
                db.query(EvolutionRelease)
                .filter(EvolutionRelease.target_kind == "skill", EvolutionRelease.stage == CANARY)
                .all()
            )
        return [
            (str(row.target_asset_id), str(row.release_id), int(row.traffic_percent or 0), row.created_at)
            for row in rows
        ]
    except Exception as exc:  # noqa: BLE001
        logger.debug("[cycle-extras] canary ledger unavailable: %s", exc)
        return []


def uplift_from_canary(
    views: Sequence[Dict[str, Any]],
    *,
    ramping: Optional[Sequence[Tuple[str, str, int, Any]]] = None,
) -> Dict[str, Optional[float]]:
    """Compare exposed vs withheld canary cohorts; returns ``None`` when sample size is insufficient."""
    from core.evolution.cycle.release import in_canary_bucket

    if ramping is None:
        ramping = canary_releases()

    uplift: Dict[str, Optional[float]] = {}
    for skill_id, release_id, traffic, started_at in ramping:
        exposed: List[bool] = []
        withheld: List[bool] = []
        for view in views:
            created_at = view.get("created_at")
            user_id = str(view.get("user_id") or "")
            if not user_id or not is_after(created_at, started_at):
                continue
            target = (
                exposed
                if in_canary_bucket(release_id=release_id, subject_id=user_id, traffic_percent=traffic)
                else withheld
            )
            target.append(view.get("verdict") == "success")

        if len(exposed) < MIN_UPLIFT_SAMPLES or len(withheld) < MIN_UPLIFT_SAMPLES:
            uplift[skill_id] = None
        else:
            uplift[skill_id] = (sum(exposed) / len(exposed)) - (sum(withheld) / len(withheld))
    return uplift


def exposure_days(skill_id: str) -> float:
    """Return days since this skill first entered ACTIVE or CANARY (``inf`` if hand-authored)."""
    try:
        from core.db.engine import SessionLocal
        from core.db.models.evolution import EvolutionRelease
        from core.evolution.constants import ACTIVE, CANARY

        with SessionLocal() as db:
            row = (
                db.query(EvolutionRelease)
                .filter(
                    EvolutionRelease.target_kind == "skill",
                    EvolutionRelease.target_asset_id == skill_id,
                    EvolutionRelease.stage.in_([ACTIVE, CANARY]),
                )
                .order_by(EvolutionRelease.created_at.asc())
                .first()
            )
    except Exception as exc:  # noqa: BLE001
        logger.debug("[cycle-extras] exposure lookup failed for %s: %s", skill_id, exc)
        return 0.0
    if row is None or row.created_at is None:
        return float("inf")
    return (datetime.now(timezone.utc) - _ensure_utc(row.created_at)).total_seconds() / 86400.0
