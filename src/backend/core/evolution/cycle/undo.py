"""Undo a release: put back what was in force before it."""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Sequence

from core.capabilities.skills.store import write as skill_store
from core.db.engine import SessionLocal
from core.evolution.constants import (
    ASSET_SKILL,
    REL_ROLLED_BACK_TO,
    ROLLBACK_GUARDRAIL,
    ROLLBACK_MANUAL,
    ROLLED_BACK,
    TARGET_KIND,
    TRIAL_KEY,
)
from core.evolution.cycle import activation_policy, activation_types
from core.evolution.generators import memory_apply

logger = logging.getLogger(__name__)


def disable_profiles_for_skill(db, skill_id: str) -> List[str]:
    """Switch off the active profiles that name ``skill_id``; returns their ids."""
    from core.db.models.evolution import EvolutionAgentProfile

    disabled: List[str] = []
    for row in db.query(EvolutionAgentProfile).filter(EvolutionAgentProfile.is_active.is_(True)).all():
        if skill_id in ((row.payload or {}).get("skill_ids") or []):
            row.is_active = False
            disabled.append(row.profile_id)
    return disabled


def governs_same_runs(row, *, task_types: Sequence[str], scope: Dict[str, Any]) -> bool:
    return set(row.task_types or []) == set(task_types) and dict(row.scope or {}) == dict(scope)


def _enable_profiles(db, profile_ids: Sequence[str]) -> List[str]:
    """Switch profiles back on, except where another one has taken over the same runs since."""
    from core.db.models.evolution import EvolutionAgentProfile

    db.flush()
    enabled: List[str] = []
    active = db.query(EvolutionAgentProfile).filter(EvolutionAgentProfile.is_active.is_(True)).all()
    for row in db.query(EvolutionAgentProfile).filter(EvolutionAgentProfile.profile_id.in_(list(profile_ids))).all():
        if any(governs_same_runs(other, task_types=row.task_types or [], scope=row.scope or {}) for other in active):
            continue
        row.is_active = True
        enabled.append(row.profile_id)
    return enabled


def _undo_skill(db, release) -> Dict[str, Any]:
    guardrails, skill_id = release.guardrails or {}, release.target_asset_id
    previous = guardrails.get("previous")
    if trial_id := guardrails.get(TRIAL_KEY):
        # The live version was never touched; only the row under trial goes.
        trial = skill_store.get_row(db, trial_id)
        return {"restored_previous": True, "deleted": skill_store.delete(db, [trial] if trial is not None else [])}

    row = skill_store.get_row(db, skill_id)
    if row is None:
        return {"restored_previous": False}
    if "previous_enabled" in guardrails:  # a retirement
        skill_store.set_enabled([row], bool(guardrails["previous_enabled"]))
        _enable_profiles(db, guardrails.get("invalidated_profiles") or [])
        return {
            "restored_previous": True,
            "touched": memory_apply.reapply(db, guardrails.get("restored_memory_ops") or []),
        }
    if previous:
        row.skill_content, row.extra_files = _previous_content(db, skill_id, release, previous)
        for attr in ("display_name", "description", "version", "tags", "allowed_tools", "is_enabled"):
            setattr(row, attr, previous[attr])
        return {"restored_previous": True}
    skill_store.set_enabled([row], False)
    return {"restored_previous": False, "invalidated_profiles": disable_profiles_for_skill(db, skill_id)}


def _previous_content(db, skill_id: str, release, previous: Dict[str, Any]):
    from core.capabilities.skills import versions
    from core.infra.exceptions import ResourceNotFoundError

    if target := str(release.rollback_version_id or previous.get("version") or ""):
        try:
            recorded = versions.get_version(db, skill_id, target)
        except ResourceNotFoundError:
            recorded = None
        if recorded is not None and recorded.skill_content == previous.get("skill_content", recorded.skill_content):
            return recorded.skill_content, recorded.extra_files
    return previous["skill_content"], previous["extra_files"]


def _undo_profile(db, release) -> Dict[str, Any]:
    from core.db.models.evolution import EvolutionAgentProfile

    guardrails, profile_id = release.guardrails or {}, release.target_asset_id
    previous = guardrails.get("previous")
    back_on = list(guardrails.get("displaced_profiles") or [])
    row = db.get(EvolutionAgentProfile, profile_id)
    if row is not None:
        row.is_active = False
        if previous:
            row.payload = previous
            row.version = str(previous.get("version") or row.version)
            row.task_types = list(previous.get("task_types") or [])
            row.scope = dict(previous.get("scope") or {})
            row.candidate_id = guardrails.get("previous_candidate_id")
            if guardrails.get("previous_active", True):
                back_on.append(profile_id)
    enabled = _enable_profiles(db, back_on)
    return {"restored_previous": bool(row is not None and previous) or bool(enabled)}


def _undo_subagent(db, release) -> Dict[str, Any]:
    from core.db.models import UserAgent

    # Kept, switched off: someone may have bound it by hand since.
    if (agent := db.get(UserAgent, release.target_asset_id)) is not None:
        agent.is_enabled = False
    return {"restored_previous": False}


_UNDO = {ASSET_SKILL: _undo_skill, TARGET_KIND: _undo_profile, "subagent": _undo_subagent}


def undo_release(release_id: str, *, actor: str, reason: str, kind: str = ROLLBACK_MANUAL) -> Dict[str, Any]:
    """Undo the newest release of an asset, restoring what it replaced; refuses any other release."""
    from core.capabilities.skills.versions import version_context
    from core.evolution.cycle.release import is_legal_transition

    if not actor or not reason:
        raise activation_types.ActivationError("audit_required", "回滚必须署名并填写理由")

    with SessionLocal() as db:
        release, candidate = activation_policy.lock_release(db, release_id)
        asset_kind, asset_id = release.target_kind, release.target_asset_id
        if asset_kind == ASSET_SKILL:
            activation_policy.capture_previous(db, asset_id)  # locks the skill against an activation
        if not is_legal_transition(release.stage, ROLLED_BACK):
            raise activation_types.ActivationError("illegal_transition", f"当前阶段 {release.stage} 无法撤销")
        activation_policy.check_newest(db, release)

        undone = _UNDO[asset_kind](db, release) if asset_kind in _UNDO else {"restored_previous": False}
        release.stage = ROLLED_BACK
        release.stage_started_at = release.rolled_back_at = datetime.now(timezone.utc)
        release.rollback_reason = reason
        release.rollback_kind = ROLLBACK_GUARDRAIL if kind == ROLLBACK_GUARDRAIL else ROLLBACK_MANUAL
        # One user's own activation never moved the candidate, so undoing it does not either.
        if candidate is not None and not (release.scope_filter or {}).get("owner_user_id"):
            candidate.status = ROLLED_BACK
        candidate_id = release.candidate_id
        reverted = memory_apply.revert(db, candidate_id=candidate_id) if candidate_id else []
        restored_ops = [op.op_id for op in reverted]
        touched = [*undone.pop("touched", []), *reverted]
        prev_ver = str(((release.guardrails or {}).get("previous") or {}).get("version") or "")
        with version_context(db, source="rollback", actor=actor, source_ref=release_id):
            db.commit()
        memory_apply.invalidate_overlays(touched)

    if asset_kind == ASSET_SKILL:
        skill_store.changed(undone.pop("deleted", []))
    try:
        from core.evolution.evidence import lineage

        lineage.record_links(
            [(asset_kind, f"{asset_id}@rolled_back", REL_ROLLED_BACK_TO, asset_kind, f"{asset_id}@{prev_ver or 'disabled'}")],
            candidate_id=candidate_id,
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("[activation] rollback lineage skipped: %s", exc)

    invalidated = undone.get("invalidated_profiles", [])
    logger.info("[activation] undid %s %s (release=%s memories restored=%d profiles invalidated=%s)", asset_kind, asset_id, release_id, len(restored_ops), invalidated)
    return {
        "release_id": release_id, "restored_previous": undone["restored_previous"],
        "restored_memory_ops": restored_ops,
        "invalidated_profiles": invalidated, "reason": reason,
    }
