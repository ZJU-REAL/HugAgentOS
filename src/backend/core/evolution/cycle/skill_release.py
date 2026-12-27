"""Ramp and retire skill releases."""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from core.capabilities.skills.store import write as skill_store
from core.db.engine import SessionLocal
from core.evolution.constants import TRIAL_KEY
from core.evolution.cycle import activation, activation_policy, activation_types
from core.evolution.cycle.undo import disable_profiles_for_skill, undo_release
from core.evolution.generators import memory_apply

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
    from core.capabilities.skills.versions import version_context
    from core.evolution.constants import ACTIVE, CANARY, CANARY_STEPS, ROLLBACK_GUARDRAIL, ROLLED_BACK, SHADOW
    from core.evolution.cycle.release import can_promote, evaluate_guardrails, next_traffic, should_auto_rollback

    if not actor:
        raise activation_types.ActivationError("actor_required", "推进发布必须署名")
    with SessionLocal() as db:
        release, candidate = activation_policy.lock_release(db, release_id)
        if (expected_stage is not None and expected_stage != release.stage) or (
            expected_traffic is not None and expected_traffic != release.traffic_percent
        ):
            raise activation_types.ActivationError(
                "release_moved", f"发布已变为 {release.stage}/{release.traffic_percent}%，请刷新后重试"
            )
        if activation_policy.is_frozen(db):
            raise activation_types.ActivationError("globally_frozen", "全局冻结开关已打开，禁止推进发布")

        activation_policy.check_newest(db, release)

        risk = str(getattr(candidate, "risk_tier", "") or "low")
        guardrails = dict(release.guardrails or {})
        completed: List[str] = list(guardrails.get("completed_verification") or [])
        proposer = str(guardrails.get("proposer") or getattr(candidate, "proposer", "") or "")

        if observed_metrics:
            breaches = evaluate_guardrails(observed_metrics, guardrail_thresholds or guardrails.get("thresholds") or {}, window="canary")
            if should_auto_rollback(breaches):
                detail = ", ".join(f"{b.metric}={b.observed}>{b.threshold}" for b in breaches)
                db.commit()
                undo_release(release_id, actor=actor, reason=f"guardrail breach: {detail}", kind=ROLLBACK_GUARDRAIL)
                return {"release_id": release_id, "stage": ROLLED_BACK, "guardrail_breaches": [b.to_dict() for b in breaches]}

        stage, traffic = str(release.stage or ""), int(release.traffic_percent or 0)
        if stage == SHADOW:
            target_stage, target_traffic = CANARY, CANARY_STEPS[0]
            completed = sorted(set(completed) | {"shadow"})
        elif stage == CANARY and traffic < CANARY_STEPS[-1]:
            target_stage, target_traffic = CANARY, next_traffic(traffic)
        elif stage == CANARY:
            target_stage, target_traffic = ACTIVE, 100
            completed = sorted(set(completed) | {"canary"})
        else:
            raise activation_types.ActivationError("not_rampable", f"当前阶段 {stage} 无法继续放量")

        allowed, reason = can_promote(
            current_stage=stage, target_stage=target_stage, risk_tier=risk,
            completed_verification=sorted(set(completed) | {"human_approval"}) if target_stage == ACTIVE else completed,
            proposer=proposer, approver=actor,
        )
        if not allowed and not (stage == target_stage == CANARY):
            raise activation_types.ActivationError("promotion_refused", reason)

        if target_stage == ACTIVE:
            if activation_policy.has_graph_conflict(candidate):
                raise activation_types.ActivationError("graph_conflict_requires_review", "候选的 L3 图谱证据存在未裁决的冲突，禁止放量到 active")
            activation_policy.check_pace(db)

        release.stage, release.traffic_percent, release.approved_by = target_stage, target_traffic, actor
        now = datetime.now(timezone.utc)
        release.stage_started_at, release.exposed_at = now, release.exposed_at or now
        guardrails["completed_verification"] = completed
        deleted: List[str] = []
        trial_id = guardrails.get(TRIAL_KEY)
        if trial_id:
            deleted = _move_trial(db, release, candidate, guardrails, activate=target_stage == ACTIVE)
        if target_stage == ACTIVE:
            guardrails["approved_by"] = actor
            if candidate is not None:
                candidate.status = ACTIVE
        release.guardrails = guardrails
        with version_context(db, source="evolution", actor=f"evolution:{actor}", source_ref=release_id):
            db.commit()
        if trial_id:
            skill_store.changed(deleted)

        logger.info("[activation] release %s → %s/%d%% by %s", release_id, target_stage, target_traffic, actor)
        return {
            "release_id": release_id, "stage": target_stage, "traffic_percent": target_traffic,
            "completed_verification": completed,
            "exposed_to": "all users in scope" if target_stage == ACTIVE else f"{target_traffic}% of users in scope",
        }


def _move_trial(db, release, candidate, guardrails: Dict[str, Any], *, activate: bool) -> List[str]:
    """Open an upgrade's trial row to its canary, or put the upgrade in the live row's place.

    Returns the ids of deleted rows. What the upgrade replaces is recorded as it is now, because the
    live version may have been edited during the trial.
    """
    trial_id, skill_id = guardrails[TRIAL_KEY], release.target_asset_id
    trial = skill_store.get_row(db, trial_id)
    if trial is None or candidate is None:
        raise activation_types.ActivationError("trial_missing", f"试运行的技能不存在: {trial_id}，请撤销该发布后重新启用")
    if not activate:
        skill_store.set_enabled([trial], True)
        return []
    previous = activation_policy.capture_previous(db, skill_id)
    skill_store.put(
        db, skill_id, owner=None, fields=activation.skill_fields(candidate, skill_id, previous), check=False
    )
    del guardrails[TRIAL_KEY]
    guardrails["previous"] = previous
    release.rollback_version_id = (previous or {}).get("version") or ""
    return skill_store.delete(db, [trial])


def retire_skill_candidate(candidate_id: str, *, approver: str) -> Dict[str, Any]:
    """Execute an approved skill retirement: disable skill, invalidate profiles, restore memories."""
    from core.db.models import AdminSkill
    from core.db.models.evolution import EvolutionRelease
    from core.evolution.constants import ACTIVE, RETIRED
    from core.evolution.cycle.release import new_release_id

    if not approver:
        raise activation_types.ActivationError("approver_required", "退役必须署名")

    with SessionLocal() as db:
        candidate = activation_policy.lock_candidate(db, candidate_id)
        if candidate.operation != "deprecate":
            raise activation_types.ActivationError("not_a_retirement", "该候选不是退役候选")
        if approver == (candidate.proposer or ""):
            raise activation_types.ActivationError("self_approval_forbidden", "生成者不能批准自己提出的退役")
        skill_id = candidate.target_asset_id
        row = db.query(AdminSkill).filter(AdminSkill.skill_id == skill_id).with_for_update().first()
        if row is None:
            raise activation_types.ActivationError("skill_not_found", f"技能不存在: {skill_id}")
        activation_policy.check_releasable(db, candidate, "skill", skill_id, beside_trial=True)

        previous_enabled = bool(row.is_enabled)
        skill_store.set_enabled([row], False)
        invalidated = disable_profiles_for_skill(db, skill_id)
        # The skill no longer carries what these memories hold, so they count in full again.
        source_candidate = activation_policy.source_candidate_for(db, skill_id)
        reverted = memory_apply.revert(db, candidate_id=source_candidate) if source_candidate else []
        restored = [op.op_id for op in reverted]
        release = EvolutionRelease(
            release_id=new_release_id(), candidate_id=candidate_id, target_kind="skill",
            target_asset_id=skill_id, stage=RETIRED, traffic_percent=0, scope_filter={},
            guardrails={"previous_enabled": previous_enabled, "invalidated_profiles": invalidated, "restored_memory_ops": restored, "proposer": candidate.proposer or ""},
            rollback_version_id=row.version or "", approved_by=approver,
        )
        db.add(release)
        candidate.status, candidate.approved_by, candidate.approved_at = ACTIVE, approver, datetime.now(timezone.utc)
        db.commit()
        skill_store.changed()
        memory_apply.invalidate_overlays(reverted)
        logger.info("[activation] retired %s (profiles invalidated=%s memories restored=%d)", skill_id, invalidated, len(restored))
        return {
            "skill_id": skill_id, "release_id": release.release_id,
            "invalidated_profiles": invalidated, "restored_memory_ops": restored,
        }
