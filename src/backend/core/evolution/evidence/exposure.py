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
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set

from core.evolution.constants import (
    ACTIVE,
    CANARY,
    EVOLUTION_PREFIX,
    SHADOW,
    TRIAL_KEY,
    TRIAL_SUFFIX,
    UNDONE_STAGES,
)

logger = logging.getLogger(__name__)


def is_evolved_skill_id(skill_id: str) -> bool:
    return str(skill_id or "").startswith(EVOLUTION_PREFIX)


def asset_of(skill_id: str) -> str:
    """The skill an id belongs to: an upgrade under trial counts as the skill it would replace."""
    sid = str(skill_id or "")
    return sid.removesuffix(TRIAL_SUFFIX) if is_evolved_skill_id(sid) else sid


def _releases_by_asset(db, asset_ids: Sequence[str]) -> Dict[str, List[Any]]:
    """Every release per asset, newest first, without the snapshots their guardrails carry."""
    from core.db.models.evolution import EvolutionRelease

    rows = (
        db.query(
            EvolutionRelease.target_asset_id, EvolutionRelease.release_id, EvolutionRelease.stage,
            EvolutionRelease.traffic_percent, EvolutionRelease.scope_filter,
            EvolutionRelease.rollback_version_id,
            EvolutionRelease.guardrails[TRIAL_KEY].as_string().label(TRIAL_KEY),
        )
        .filter(
            EvolutionRelease.target_kind == "skill",
            EvolutionRelease.target_asset_id.in_(list(asset_ids)),
        )
        .order_by(EvolutionRelease.created_at.desc())
        .all()
    )
    releases: Dict[str, List[Any]] = {}
    for row in rows:
        releases.setdefault(row.target_asset_id, []).append(row)
    return releases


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


def _reaches(release, *, user_id: str, tenant_id: str) -> bool:
    from core.evolution.cycle.release import in_canary_bucket

    if not _scope_permits(release, user_id=user_id, tenant_id=tenant_id):
        return False
    stage = str(release.stage or "")
    return stage == ACTIVE or (
        stage == CANARY
        and in_canary_bucket(
            release_id=release.release_id,
            subject_id=user_id,
            traffic_percent=int(release.traffic_percent or 0),
        )
    )


def _served_id(asset_id: str, releases: Sequence[Any], **subject: str) -> Optional[str]:
    """The skill row this subject gets for an asset, or ``None``. ``releases`` are newest first."""
    for release in releases:
        if release.stage in UNDONE_STAGES:
            if not release.rollback_version_id:
                return None  # nothing was live before it, so its undo restored nothing
            continue
        if release.trial_skill_id:
            # An upgrade under trial: whoever it does not reach keeps the live version.
            if _reaches(release, **subject):
                return str(release.trial_skill_id)
            continue
        return asset_id if _reaches(release, **subject) else None
    return None


def visible_evolved_skill_ids(
    db,
    candidate_ids: Iterable[str],
    *,
    user_id: str,
    tenant_id: str = "default",
) -> Set[str]:
    """The evolved skill rows this subject may load for the assets among ``candidate_ids``."""
    assets = sorted({asset_of(sid) for sid in candidate_ids if is_evolved_skill_id(sid)})
    if not assets:
        return set()

    try:
        releases = _releases_by_asset(db, assets)
    except Exception as exc:  # noqa: BLE001
        # Fail closed: without release state nothing shows the change was vetted.
        logger.warning("[exposure] release lookup failed, withholding evolved skills: %s", exc)
        return set()

    served = (
        _served_id(asset, releases.get(asset, ()), user_id=user_id, tenant_id=tenant_id)
        for asset in assets
    )
    return {skill_id for skill_id in served if skill_id}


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
    """Drop evolved skills this subject is not entitled to, and swap in an upgrade they are trying;
    keep everything else.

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

    kept: List[str] = []
    for sid in ids:
        # A subject in the trial of an upgrade gets it in place of the live version.
        served = f"{sid}{TRIAL_SUFFIX}" if f"{sid}{TRIAL_SUFFIX}" in allowed else sid
        if (not is_evolved_skill_id(sid) or served in allowed) and served not in kept:
            kept.append(served)
    return kept


def exposure_state(db, skill_id: str) -> Dict[str, object]:
    """Human-readable exposure of one evolved skill, for the console."""
    releases = _releases_by_asset(db, [skill_id]).get(skill_id, [])
    release = next((r for r in releases if r.stage not in UNDONE_STAGES), releases[0] if releases else None)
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
