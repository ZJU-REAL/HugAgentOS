"""Skill dependency request lifecycle.

A skill whose declared dependencies are missing in the sandbox is soft-disabled
(``dep_status='installing'``, excluded from runtime loading) with a pending
request visible to admins on the "Sandbox Dependencies" admin page.

Two admin outcomes:
1. Rebuild the sandbox -> after the rebuild finishes, **probe again** package by
   package; only truly installed ones are set to ``satisfied`` and restored to
   ``ready``; still-missing ones stay pending (with a refreshed missing list).
2. Reject -> request set to ``rejected`` + reason recorded, skill
   ``dep_status='rejected'`` (stays soft-disabled), reason surfaced to the user.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from core.capabilities.constants import DEP_KINDS
from core.capabilities.skills.deps.prober import probe_still_missing
from core.capabilities.skills.store import write as skill_store
from core.foundation.db.models import AdminSkill, SkillDependencyRequest
from core.foundation.db.threads import run_in_session
from core.foundation.infra.time import utc_now
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


def _extract_declared(dependencies: Optional[dict]) -> dict:
    """Non-empty pip/npm/apt entries of a detect_dependencies result."""
    deps = dependencies or {}
    return {k: deps.get(k) or [] for k in DEP_KINDS if deps.get(k)}


def _skills_by_id(db: Session, skill_ids: set[str]) -> dict[str, Any]:
    """Display name and dependencies by skill id (not the skills' text and attachments)."""
    if not skill_ids:
        return {}
    return {
        skill.skill_id: skill
        for skill in db.query(AdminSkill.skill_id, AdminSkill.display_name, AdminSkill.dependencies)
        .filter(AdminSkill.skill_id.in_(skill_ids)).all()
    }


def list_pending(db: Session) -> list[dict[str, Any]]:
    """Skills awaiting dependency installation, for the admin "Sandbox Dependencies" page."""
    rows = (
        db.query(SkillDependencyRequest)
        .filter(SkillDependencyRequest.status == "pending")
        .order_by(SkillDependencyRequest.created_at)
        .all()
    )
    skills = _skills_by_id(db, {r.skill_id for r in rows})
    out: list[dict[str, Any]] = []
    for r in rows:
        sk = skills.get(r.skill_id)
        out.append({
            "request_id": r.request_id,
            "skill_id": r.skill_id,
            "skill_name": sk.display_name if sk else r.skill_id,
            "user_id": r.user_id,
            "missing": r.missing or {},
            "created_at": r.created_at.isoformat() if r.created_at else None,
        })
    return out


def reject_pending(
    db: Session,
    request_id: str,
    *,
    reason: Optional[str] = None,
    rejected_by: Optional[str] = None,
) -> bool:
    """Reject a pending request; False when there is no such pending request."""
    req = (
        db.query(SkillDependencyRequest)
        .filter(
            SkillDependencyRequest.request_id == request_id,
            SkillDependencyRequest.status == "pending",
        )
        .first()
    )
    if req is None:
        return False
    req.status = "rejected"
    req.reason = (reason or "").strip() or None
    req.rejected_at = utc_now()
    req.rejected_by = rejected_by
    skill = db.query(AdminSkill).filter(AdminSkill.skill_id == req.skill_id).first()
    if skill is not None:
        skill.dep_status = "rejected"
    db.commit()
    if skill is not None:
        skill_store.changed()
    logger.info("[skill-deps] request %s rejected by %s (skill=%s)", request_id, rejected_by, req.skill_id)
    return True


def get_reject_reason(db: Session, skill_id: str) -> Optional[str]:
    """The most recent rejection reason, shown to the user."""
    req = (
        db.query(SkillDependencyRequest)
        .filter(
            SkillDependencyRequest.skill_id == skill_id,
            SkillDependencyRequest.status == "rejected",
        )
        .order_by(SkillDependencyRequest.rejected_at.desc())
        .first()
    )
    return (req.reason if req else None) or None


def _pending_declarations(db: Session) -> list[tuple[str, dict]]:
    rows = (
        db.query(SkillDependencyRequest)
        .filter(SkillDependencyRequest.status == "pending")
        .all()
    )
    skills = _skills_by_id(db, {r.skill_id for r in rows})
    out = []
    for r in rows:
        skill = skills.get(r.skill_id)
        out.append((r.request_id, _extract_declared(skill.dependencies if skill else None)))
    return out


def _record_probes(db: Session, run_id: str, probes: dict[str, Optional[dict]]) -> dict[str, int]:
    now = utc_now()
    satisfied = 0
    still_pending = 0
    skills_changed = False
    for request_id, probed in probes.items():
        r = db.get(SkillDependencyRequest, request_id)
        if probed is None or r is None or r.status != "pending":
            still_pending += 1
            continue
        missing = {k: v for k, v in probed.items() if v}
        if not missing:
            skill = db.query(AdminSkill).filter(AdminSkill.skill_id == r.skill_id).first()
            r.status = "satisfied"
            r.satisfied_at = now
            r.satisfied_by_run_id = run_id
            if skill is not None and skill.dep_status != "ready":
                skill.dep_status = "ready"
                skills_changed = True
            satisfied += 1
        else:
            r.missing = missing
            still_pending += 1
    db.commit()
    if skills_changed:
        skill_store.changed()
    return {"satisfied": satisfied, "still_pending": still_pending}


async def verify_pending_after_rebuild(run_id: str) -> dict[str, int]:
    """After a successful sandbox rebuild, re-probe each pending request's skill.

    Inconclusive probes stay pending.
    """
    pending = await run_in_session(_pending_declarations)
    if not pending:
        return {"satisfied": 0, "still_pending": 0}

    probes: dict[str, Optional[dict]] = {}
    for request_id, declared in pending:
        # Skill no longer declares dependencies (edited/emptied) -> treat as satisfied.
        probes[request_id] = (
            await probe_still_missing(declared) if declared else {k: [] for k in DEP_KINDS}
        )
    result = await run_in_session(_record_probes, run_id, probes)
    logger.info(
        "[skill-deps] rebuild %s verified: satisfied=%d still_pending=%d",
        run_id, result["satisfied"], result["still_pending"],
    )
    return result
