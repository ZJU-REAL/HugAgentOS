"""Ramp, roll back and retire skill releases."""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from core.capabilities.skills.store import write as skill_store
from core.db.engine import SessionLocal
from core.evolution.cycle import activation_policy, activation_types

logger = logging.getLogger(__name__)


def _invalidate_profiles_for_skill(db, skill_id: str) -> List[str]:
    from core.db.models.evolution import EvolutionAgentProfile

    invalidated: List[str] = []
    for profile_row in db.query(EvolutionAgentProfile).filter(EvolutionAgentProfile.is_active.is_(True)).all():
        if skill_id in ((profile_row.payload or {}).get("skill_ids") or []):
            profile_row.is_active = False
            invalidated.append(profile_row.profile_id)
    return invalidated


def advance_skill_release(
    release_id: str,
    *,
    actor: str,
    observed_metrics: Optional[Dict[str, float]] = None,
    guardrail_thresholds: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """Ramp a release one step: shadow -> canary 5 -> 25 -> 100 -> active."""
    from core.db.models.evolution import EvolutionCandidate, EvolutionRelease
    from core.evolution.constants import ACTIVE, CANARY, CANARY_STEPS, ROLLBACK_GUARDRAIL, ROLLED_BACK, SHADOW
    from core.evolution.cycle.release import can_promote, evaluate_guardrails, next_traffic, should_auto_rollback

    if not actor:
        raise activation_types.ActivationError("actor_required", "推进发布必须署名")
    with SessionLocal() as db:
        release = db.get(EvolutionRelease, release_id)
        if release is None:
            raise activation_types.ActivationError("release_not_found", f"发布记录不存在: {release_id}")
        if activation_policy.is_frozen(db):
            raise activation_types.ActivationError("globally_frozen", "全局冻结开关已打开，禁止推进发布")

        candidate = db.get(EvolutionCandidate, release.candidate_id)
        risk = str(getattr(candidate, "risk_tier", "") or "low")
        guardrails = dict(release.guardrails or {})
        completed: List[str] = list(guardrails.get("completed_verification") or [])
        proposer = str(guardrails.get("proposer") or getattr(candidate, "proposer", "") or "")

        if observed_metrics:
            breaches = evaluate_guardrails(observed_metrics, guardrail_thresholds or guardrails.get("thresholds") or {}, window="canary")
            if should_auto_rollback(breaches):
                detail = ", ".join(f"{b.metric}={b.observed}>{b.threshold}" for b in breaches)
                db.commit()
                rollback_skill_activation(release_id, actor=actor, reason=f"guardrail breach: {detail}", kind=ROLLBACK_GUARDRAIL)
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
            activation_policy.check_pace(db, tenant_id=str((release.scope_filter or {}).get("tenant_id") or "default"))

        release.stage, release.traffic_percent, release.approved_by = target_stage, target_traffic, actor
        guardrails["completed_verification"] = completed
        if target_stage == ACTIVE:
            guardrails["approved_by"] = actor
            if candidate is not None:
                candidate.status = ACTIVE
        release.guardrails = guardrails
        db.commit()

        logger.info("[activation] release %s → %s/%d%% by %s", release_id, target_stage, target_traffic, actor)
        return {
            "release_id": release_id, "stage": target_stage, "traffic_percent": target_traffic,
            "completed_verification": completed,
            "exposed_to": "all users in scope" if target_stage == ACTIVE else f"{target_traffic}% of users in scope",
        }


def rollback_skill_activation(release_id: str, *, actor: str, reason: str, kind: str = "manual") -> Dict[str, Any]:
    """Undo a skill materialisation, restoring the prior snapshot or disabling the skill."""
    from core.capabilities.skills.versions import version_context
    from core.db.models import AdminSkill
    from core.db.models.evolution import EvolutionCandidate, EvolutionRelease
    from core.evolution.constants import ROLLBACK_GUARDRAIL, ROLLBACK_MANUAL, ROLLED_BACK

    if not actor or not reason:
        raise activation_types.ActivationError("audit_required", "回滚必须署名并填写理由")

    with SessionLocal() as db:
        release = db.get(EvolutionRelease, release_id)
        if release is None:
            raise activation_types.ActivationError("release_not_found", f"发布记录不存在: {release_id}")
        previous = (release.guardrails or {}).get("previous")
        skill_id = release.target_asset_id
        row = db.query(AdminSkill).filter(AdminSkill.skill_id == skill_id).first()
        invalidated: List[str] = []
        if row is not None:
            if previous:
                content, files = _previous_content(db, skill_id, release, previous)
                row.skill_content, row.extra_files = content, files
                for attr in ("display_name", "description", "version", "tags", "allowed_tools", "is_enabled"):
                    setattr(row, attr, previous[attr])
            else:
                skill_store.set_enabled([row], False)
                invalidated = _invalidate_profiles_for_skill(db, skill_id)

        release.stage = ROLLED_BACK
        release.rolled_back_at = datetime.now(timezone.utc)
        release.rollback_reason = reason
        release.rollback_kind = ROLLBACK_GUARDRAIL if kind == ROLLBACK_GUARDRAIL else ROLLBACK_MANUAL
        if (candidate := db.get(EvolutionCandidate, release.candidate_id)) is not None:
            candidate.status = ROLLED_BACK
        candidate_id = release.candidate_id
        with version_context(db, source="rollback", actor=actor, source_ref=release_id):
            db.commit()
        if row is not None:
            skill_store.changed()

    from core.evolution.generators.memory_apply import revert_memory_ops

    restored = revert_memory_ops(candidate_id=candidate_id) if candidate_id else {}
    try:
        from core.evolution.constants import REL_ROLLED_BACK_TO
        from core.evolution.evidence import lineage

        prev_ver = str((previous or {}).get("version") or "")
        lineage.record_links(
            [("skill", f"{skill_id}@rolled_back", REL_ROLLED_BACK_TO, "skill", f"{skill_id}@{prev_ver or 'disabled'}")],
            candidate_id=candidate_id,
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("[activation] rollback lineage skipped: %s", exc)

    logger.info("[activation] rolled back %s (release=%s memories restored=%d profiles invalidated=%s)", skill_id, release_id, len(restored.get("reverted", [])), invalidated)
    return {
        "release_id": release_id, "restored_previous": bool(previous),
        "restored_memory_ops": restored.get("reverted", []),
        "invalidated_profiles": invalidated, "reason": reason,
    }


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


def retire_skill_candidate(candidate_id: str, *, approver: str) -> Dict[str, Any]:
    """Execute an approved skill retirement: disable skill, invalidate profiles, restore memories."""
    from core.db.models import AdminSkill
    from core.db.models.evolution import EvolutionCandidate, EvolutionRelease
    from core.evolution.constants import ACTIVE, RETIRED
    from core.evolution.cycle.release import new_release_id

    if not approver:
        raise activation_types.ActivationError("approver_required", "退役必须署名")

    with SessionLocal() as db:
        candidate = db.get(EvolutionCandidate, candidate_id)
        if candidate is None:
            raise activation_types.ActivationError("candidate_not_found", f"候选不存在: {candidate_id}")
        if candidate.operation != "deprecate":
            raise activation_types.ActivationError("not_a_retirement", "该候选不是退役候选")
        if approver == (candidate.proposer or ""):
            raise activation_types.ActivationError("self_approval_forbidden", "生成者不能批准自己提出的退役")
        skill_id = candidate.target_asset_id
        row = db.query(AdminSkill).filter(AdminSkill.skill_id == skill_id).first()
        if row is None:
            raise activation_types.ActivationError("skill_not_found", f"技能不存在: {skill_id}")

        previous_enabled = bool(row.is_enabled)
        skill_store.set_enabled([row], False)
        invalidated = _invalidate_profiles_for_skill(db, skill_id)
        release = EvolutionRelease(
            release_id=new_release_id(), candidate_id=candidate_id, target_kind="skill",
            target_asset_id=skill_id, stage=RETIRED, traffic_percent=0, scope_filter={},
            guardrails={"previous_enabled": previous_enabled, "invalidated_profiles": invalidated, "proposer": candidate.proposer or ""},
            rollback_version_id=row.version or "", approved_by=approver,
        )
        db.add(release)
        candidate.status, candidate.approved_by, candidate.approved_at = ACTIVE, approver, datetime.now(timezone.utc)
        db.commit()
        skill_store.changed()

        from core.evolution.generators.memory_apply import revert_memory_ops

        source_candidate = activation_policy.source_candidate_for(db, skill_id)
        restored = revert_memory_ops(candidate_id=source_candidate) if source_candidate else {}
        logger.info("[activation] retired %s (profiles invalidated=%s memories restored=%d)", skill_id, invalidated, len(restored.get("reverted", [])))
        return {
            "skill_id": skill_id, "release_id": release.release_id,
            "invalidated_profiles": invalidated, "restored_memory_ops": restored.get("reverted", []),
        }
