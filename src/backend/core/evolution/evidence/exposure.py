"""Who may load an evolved skill right now, decided from its release record.

* **Fail closed.** An evolved skill with no readable, in-flight release is not
  exposed: guessing "yes" would let an unvetted change reach everyone.
* **Shadow reaches nobody.**
* **Bucketing is stable per (release, subject)**, so a user does not flip between
  versions mid-ramp and the assignment can be recomputed during analysis.

Only ids carrying the evolution prefix are ever filtered, so this cannot hide a
hand-authored skill.
"""

from __future__ import annotations

import logging
from typing import Dict, Iterable, List, Sequence, Set

from core.evolution.constants import ACTIVE, CANARY, EVOLUTION_PREFIX, SHADOW

logger = logging.getLogger(__name__)


def is_evolved_skill_id(skill_id: str) -> bool:
    return str(skill_id or "").startswith(EVOLUTION_PREFIX)


def _latest_releases_by_asset(db, asset_ids: Sequence[str]) -> Dict[str, object]:
    """The most recent release per asset.

    Only the newest row describes the current state: an older ``active`` row must
    not resurrect a rolled-back skill.
    """
    from core.db.models.evolution import EvolutionRelease

    rows = (
        db.query(EvolutionRelease)
        .filter(
            EvolutionRelease.target_kind == "skill",
            EvolutionRelease.target_asset_id.in_(list(asset_ids)),
        )
        .order_by(EvolutionRelease.created_at.asc())
        .all()
    )
    return {row.target_asset_id: row for row in rows}


def _scope_permits(release, *, user_id: str, tenant_id: str) -> bool:
    """Whether the release's declared scope covers this subject.

    ``scope_filter`` is written at activation from the candidate's IR. An empty
    filter means deployment-wide, which is only reachable for a candidate whose
    IR asked for it.
    """
    scope = release.scope_filter or {}
    owner = str(scope.get("owner_user_id") or "")
    if owner:
        return owner == user_id
    tenant = str(scope.get("tenant_id") or "")
    return not tenant or tenant == (tenant_id or "default")


def visible_evolved_skill_ids(
    db,
    candidate_ids: Iterable[str],
    *,
    user_id: str,
    tenant_id: str = "default",
) -> Set[str]:
    """Of ``candidate_ids``, the evolved skill ids this subject may load."""
    from core.evolution.cycle.release import in_canary_bucket

    evolved = {sid for sid in candidate_ids if is_evolved_skill_id(sid)}
    if not evolved:
        return set()

    try:
        latest = _latest_releases_by_asset(db, sorted(evolved))
    except Exception as exc:  # noqa: BLE001
        # Fail closed: without release state nothing shows the change was vetted.
        logger.warning("[exposure] release lookup failed, withholding evolved skills: %s", exc)
        return set()

    visible: Set[str] = set()
    for skill_id in sorted(evolved):
        release = latest.get(skill_id)
        if release is None:
            continue
        if not _scope_permits(release, user_id=user_id, tenant_id=tenant_id):
            continue
        stage = str(release.stage or "")
        if stage == ACTIVE:
            visible.add(skill_id)
        elif stage == CANARY and in_canary_bucket(
            release_id=release.release_id,
            subject_id=user_id,
            traffic_percent=int(release.traffic_percent or 0),
        ):
            visible.add(skill_id)
        # Every other stage is not exposed.
    return visible


def _applicable_by_manifest(db, skill_ids: Set[str], *, task_type: str) -> Set[str]:
    """Of ``skill_ids``, those whose evolution manifest permits ``task_type``.

    The manifest is the machine-readable boundary compiled from L3 evidence;
    a skill whose graph evidence excluded this task type must not be offered
    for it. Skills without a manifest (hand-authored, pre-manifest) pass.
    """
    from core.db.models import AdminSkill
    from core.evolution.assessment.applicability import load_manifest, manifest_permits

    rows = (
        db.query(AdminSkill.skill_id, AdminSkill.extra_files)
        .filter(AdminSkill.skill_id.in_(sorted(skill_ids)))
        .all()
    )
    manifests = {skill_id: load_manifest(extra) for skill_id, extra in rows}
    permitted: Set[str] = set()
    for skill_id in skill_ids:
        ok, reason = manifest_permits(manifests.get(skill_id), task_type=task_type)
        if ok:
            permitted.add(skill_id)
        else:
            logger.info("[exposure] %s withheld by manifest: %s", skill_id, reason)
    return permitted


def filter_skill_ids(
    skill_ids: Sequence[str],
    *,
    user_id: str,
    tenant_id: str = "default",
    task_type: str = "",
    db=None,
) -> List[str]:
    """Drop evolved skills this subject is not entitled to; keep everything else.

    Called on the request path, so it does nothing at all when the list contains
    no evolved ids — the common case, and one that must not cost a query.

    ``task_type``, when the caller knows it, also applies the manifest's
    applicability boundary.
    """
    ids = [sid for sid in skill_ids if sid]
    if not any(is_evolved_skill_id(sid) for sid in ids):
        return ids

    def _resolve(session) -> Set[str]:
        allowed = visible_evolved_skill_ids(
            session, ids, user_id=user_id or "", tenant_id=tenant_id or "default"
        )
        if allowed and task_type:
            allowed = _applicable_by_manifest(session, allowed, task_type=task_type)
        return allowed

    try:
        if db is not None:
            allowed = _resolve(db)
        else:
            from core.db.engine import SessionLocal

            with SessionLocal() as session:
                allowed = _resolve(session)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[exposure] gate failed, withholding evolved skills: %s", exc)
        allowed = set()

    return [sid for sid in ids if not is_evolved_skill_id(sid) or sid in allowed]


def exposure_state(db, skill_id: str) -> Dict[str, object]:
    """Human-readable exposure of one evolved skill, for the console."""
    release = _latest_releases_by_asset(db, [skill_id]).get(skill_id)
    if release is None:
        return {"skill_id": skill_id, "stage": "none", "exposed_to": "nobody"}
    stage = str(release.stage or "")
    if stage == ACTIVE:
        reach = "all users in scope"
    elif stage == CANARY:
        reach = f"{int(release.traffic_percent or 0)}% of users in scope"
    elif stage == SHADOW:
        reach = "nobody (shadow)"
    else:
        reach = "nobody"
    return {
        "skill_id": skill_id,
        "release_id": release.release_id,
        "stage": stage,
        "traffic_percent": int(release.traffic_percent or 0),
        "scope": release.scope_filter or {},
        "exposed_to": reach,
    }
