"""Ramp and retire skill releases."""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

from core.capabilities.skills.store import write as skill_store
from core.capabilities.skills.versions import version_context
from core.evolution.constants import (
    ACTIVE,
    CANARY,
    CANARY_STEPS,
    RETIRED,
    ROLLBACK_GUARDRAIL,
    ROLLED_BACK,
    SHADOW,
    TRIAL_KEY,
)
from core.evolution.release import activation, memory_ops, policy
from core.evolution.release.policy import ActivationError
from core.evolution.release.stages import (
    GuardrailBreach,
    can_promote,
    evaluate_guardrails,
    new_release_id,
    next_traffic,
    should_auto_rollback,
)
from core.evolution.release.undo import disable_profiles_for_skill, undo_release
from core.foundation.db.engine import SessionLocal
from core.foundation.db.models import AdminSkill
from core.foundation.db.models.evolution import EvolutionRelease
from core.foundation.infra.time import utc_now

logger = logging.getLogger(__name__)


def advance_skill_release(
    release_id: str,
    *,
    actor: str,
    observed_metrics: Optional[Dict[str, float]] = None,
    guardrail_thresholds: Optional[Dict[str, float]] = None,
    expected_stage: Optional[str] = None,
    expected_traffic: Optional[int] = None,
) -> Dict[str, Any]:
    """Ramp a release one step: shadow -> canary 5 -> 25 -> 100 -> active.

    ``expected_*`` are what the operator saw; a release that has moved since is not ramped again.
    """

    if not actor:
        raise ActivationError("actor_required", "推进发布必须署名")
    with SessionLocal() as db:
        release, candidate = policy.lock_release(db, release_id)
        if (expected_stage is not None and expected_stage != release.stage) or (
            expected_traffic is not None and expected_traffic != release.traffic_percent
        ):
            raise ActivationError(
                "release_moved",
                f"发布已变为 {release.stage}/{release.traffic_percent}%，请刷新后重试",
            )
        if policy.is_frozen(db):
            raise ActivationError("globally_frozen", "全局冻结开关已打开，禁止推进发布")

        policy.check_newest(db, release)

        guardrails = dict(release.guardrails or {})
        thresholds = guardrail_thresholds or guardrails.get("thresholds") or {}
        breaches = evaluate_guardrails(observed_metrics or {}, thresholds, window="canary")
        if should_auto_rollback(breaches):
            db.commit()  # the undo takes its own locks
            return _roll_back(release_id, breaches, actor=actor)

        target_stage, target_traffic, completed = _next_step(release, guardrails)
        _check_ramp(db, release, candidate, target_stage, completed, actor=actor)

        release.stage, release.traffic_percent, release.approved_by = (
            target_stage,
            target_traffic,
            actor,
        )
        now = utc_now()
        release.stage_started_at, release.exposed_at = now, release.exposed_at or now
        guardrails["completed_verification"] = completed
        deleted: List[str] = []
        trial_id = guardrails.get(TRIAL_KEY)
        if trial_id:
            deleted = _move_trial(
                db, release, candidate, guardrails, activate=target_stage == ACTIVE
            )
        if target_stage == ACTIVE:
            guardrails["approved_by"] = actor
            if candidate is not None:
                candidate.status = ACTIVE
        release.guardrails = guardrails
        with version_context(
            db, source="evolution", actor=f"evolution:{actor}", source_ref=release_id
        ):
            db.commit()
        if trial_id:
            skill_store.changed(deleted)

        logger.info(
            "[activation] release %s → %s/%d%% by %s",
            release_id,
            target_stage,
            target_traffic,
            actor,
        )
        return {
            "release_id": release_id,
            "stage": target_stage,
            "traffic_percent": target_traffic,
            "completed_verification": completed,
            "exposed_to": (
                "all users in scope"
                if target_stage == ACTIVE
                else f"{target_traffic}% of users in scope"
            ),
        }


def _roll_back(release_id: str, breaches: List[GuardrailBreach], *, actor: str) -> Dict[str, Any]:
    detail = ", ".join(f"{b.metric}={b.observed}>{b.threshold}" for b in breaches)
    undo_release(
        release_id, actor=actor, reason=f"guardrail breach: {detail}", kind=ROLLBACK_GUARDRAIL
    )
    return {
        "release_id": release_id,
        "stage": ROLLED_BACK,
        "guardrail_breaches": [b.to_dict() for b in breaches],
    }


def _next_step(release, guardrails: Dict[str, Any]) -> Tuple[str, int, List[str]]:
    """The stage and traffic after this one, and the verification finished by leaving this one."""
    stage, traffic = str(release.stage or ""), int(release.traffic_percent or 0)
    completed = set(guardrails.get("completed_verification") or [])
    if stage == SHADOW:
        return CANARY, CANARY_STEPS[0], sorted(completed | {"shadow"})
    if stage != CANARY:
        raise ActivationError("not_rampable", f"当前阶段 {stage} 无法继续放量")
    if traffic < CANARY_STEPS[-1]:
        return CANARY, next_traffic(traffic), list(guardrails.get("completed_verification") or [])
    return ACTIVE, 100, sorted(completed | {"canary"})


def _check_ramp(
    db, release, candidate, target_stage: str, completed: List[str], *, actor: str
) -> None:
    """Refuse a step the risk tier has not earned, or one that would go live at a bad moment."""
    going_live = target_stage == ACTIVE
    guardrails = release.guardrails or {}
    allowed, reason = can_promote(
        current_stage=str(release.stage or ""),
        target_stage=target_stage,
        risk_tier=str(getattr(candidate, "risk_tier", "") or "low"),
        completed_verification=(
            sorted(set(completed) | {"human_approval"}) if going_live else completed
        ),
        proposer=str(guardrails.get("proposer") or getattr(candidate, "proposer", "") or ""),
        approver=actor,
    )
    if not allowed and not (release.stage == target_stage == CANARY):
        raise ActivationError("promotion_refused", reason)
    if going_live:
        if policy.has_graph_conflict(candidate):
            raise ActivationError(
                "graph_conflict_requires_review",
                "候选的 L3 图谱证据存在未裁决的冲突，禁止放量到 active",
            )
        policy.check_pace(db)


def _move_trial(db, release, candidate, guardrails: Dict[str, Any], *, activate: bool) -> List[str]:
    """Open an upgrade's trial row to its canary, or put the upgrade in the live row's place.

    Returns the ids of deleted rows. What the upgrade replaces is recorded as it is now, because the
    live version may have been edited during the trial.
    """
    trial_id, skill_id = guardrails[TRIAL_KEY], release.target_asset_id
    trial = skill_store.get_row(db, trial_id)
    if trial is None or candidate is None:
        raise ActivationError(
            "trial_missing", f"试运行的技能不存在: {trial_id}，请撤销该发布后重新启用"
        )
    if not activate:
        skill_store.set_enabled([trial], True)
        return []
    previous = policy.capture_previous(db, skill_id)
    skill_store.put(
        db,
        skill_id,
        owner=None,
        fields=activation.skill_fields(candidate, skill_id, previous),
        check=False,
    )
    del guardrails[TRIAL_KEY]
    guardrails["previous"] = previous
    release.rollback_version_id = (previous or {}).get("version") or ""
    return skill_store.delete(db, [trial])


def retire_skill_candidate(candidate_id: str, *, approver: str) -> Dict[str, Any]:
    """Execute an approved skill retirement: disable skill, invalidate profiles, restore memories."""

    if not approver:
        raise ActivationError("approver_required", "退役必须署名")

    with SessionLocal() as db:
        candidate = policy.lock_candidate(db, candidate_id)
        if candidate.operation != "deprecate":
            raise ActivationError("not_a_retirement", "该候选不是退役候选")
        if approver == (candidate.proposer or ""):
            raise ActivationError("self_approval_forbidden", "生成者不能批准自己提出的退役")
        skill_id = candidate.target_asset_id
        row = db.query(AdminSkill).filter(AdminSkill.skill_id == skill_id).with_for_update().first()
        if row is None:
            raise ActivationError("skill_not_found", f"技能不存在: {skill_id}")
        policy.check_releasable(db, candidate, "skill", skill_id, beside_trial=True)

        previous_enabled = bool(row.is_enabled)
        skill_store.set_enabled([row], False)
        invalidated = disable_profiles_for_skill(db, skill_id)
        # The skill no longer carries what these memories hold, so they count in full again.
        source_candidate = policy.source_candidate_for(db, skill_id)
        reverted = memory_ops.revert(db, candidate_id=source_candidate) if source_candidate else []
        restored = [op.op_id for op in reverted]
        release = EvolutionRelease(
            release_id=new_release_id(),
            candidate_id=candidate_id,
            target_kind="skill",
            target_asset_id=skill_id,
            stage=RETIRED,
            traffic_percent=0,
            scope_filter={},
            guardrails={
                "previous_enabled": previous_enabled,
                "invalidated_profiles": invalidated,
                "restored_memory_ops": restored,
                "proposer": candidate.proposer or "",
            },
            rollback_version_id=row.version or "",
            approved_by=approver,
        )
        db.add(release)
        candidate.status, candidate.approved_by, candidate.approved_at = ACTIVE, approver, utc_now()
        db.commit()
        skill_store.changed()
        memory_ops.invalidate_overlays(reverted)
        logger.info(
            "[activation] retired %s (profiles invalidated=%s memories restored=%d)",
            skill_id,
            invalidated,
            len(restored),
        )
        return {
            "skill_id": skill_id,
            "release_id": release.release_id,
            "invalidated_profiles": invalidated,
            "restored_memory_ops": restored,
        }
