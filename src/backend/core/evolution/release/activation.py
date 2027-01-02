"""Materialise an approved skill candidate at the release stage it has earned."""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional, Tuple

from core.capabilities.skills.store import write as skill_store
from core.capabilities.skills.versions import version_context
from core.evolution.constants import (
    ACTIVE,
    EVOLUTION_PREFIX,
    REPLAY_PASSED,
    TRIAL_KEY,
    TRIAL_SUFFIX,
)
from core.evolution.drafting.skill_text import render_skill_markdown, validate_draft
from core.evolution.evidence import lineage
from core.evolution.release import memory_ops, policy, skill_document
from core.evolution.release.policy import ActivationError
from core.evolution.release.skill_document import SkillChange
from core.evolution.release.stages import new_release_id
from core.foundation.db.engine import SessionLocal
from core.foundation.db.models.evolution import EvolutionRelease
from core.foundation.infra.time import utc_now

_EVOLUTION_TAG = "evolved"
_MANIFEST_FILE = "evolution_manifest.json"  # what the skill was compiled for, among its files

logger = logging.getLogger(__name__)


def _skill_content(candidate, skill_id: str, change: SkillChange) -> Dict[str, Any]:
    """The text columns of the skill and the tools it may call."""
    evidence_count = len(candidate.evidence_refs or [])
    rationale = candidate.hypothesis or ""
    if (document := change.document) is not None:
        tools = [str(t) for t in (document.get("allowed_tools") or [])]
        written = {
            "skill_id": skill_id,
            "display_name": str(document.get("display_name") or ""),
            "description": str(document.get("description") or ""),
            "body": skill_document.body_of(str(document.get("content") or "")),
        }
        if violations := validate_draft(**written, allowed_tools=tools):
            raise ActivationError(
                "draft_failed_validation", f"技能正文未通过机器校验，拒绝物化: {violations}"
            )
        return {
            "display_name": written["display_name"],
            "description": written["description"],
            "skill_content": render_skill_markdown(
                **written, support=evidence_count, rationale=rationale
            ),
            "allowed_tools": tools,
        }

    tools, rules_only = change.effective_tools, change.rules_only
    if not tools:
        raise ActivationError(
            "no_tool_sequence", "候选既未声明工具顺序、也未携带顺序约束，无法物化"
        )
    label = skill_document.skill_label(tools, rules_only=rules_only)
    description = skill_document.skill_description(tools, change.constraints, rules_only=rules_only)
    return {
        "display_name": label,
        "description": description,
        "skill_content": skill_document.skill_markdown(
            skill_id=skill_id,
            label=label,
            description=description,
            tools=tools,
            evidence=evidence_count,
            constraints=change.constraints,
            rationale=rationale,
            rules_only=rules_only,
        ),
        "allowed_tools": tools,
    }


def skill_fields(
    candidate, skill_id: str, previous: Optional[Dict[str, Any]], *, personal: bool = False
) -> Dict[str, Any]:
    """The columns of the skill row ``skill_id`` this candidate describes, on top of ``previous``."""
    change = SkillChange.from_ir(candidate.ir)
    content = _skill_content(candidate, skill_id, change)
    extra_files = {
        **(previous or {}).get("extra_files", {}),
        "tool_sequence.json": _json(content["allowed_tools"]),
        "ordering_constraints.json": _json(change.constraints),
    }
    if manifest := change.manifest:
        scope = "personal" if personal else str(manifest.get("scope") or "workspace")
        extra_files[_MANIFEST_FILE] = _json({**manifest, "scope": scope})
    return {
        **content,
        "version": policy.next_version(previous),
        "tags": sorted(set((previous or {}).get("tags", [])) | {_EVOLUTION_TAG}),
        "extra_files": extra_files,
        "is_enabled": True,
    }


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _skill_id_for(target_asset_id: str, owner_user_id: Optional[str]) -> str:
    skill_id = target_asset_id
    if not skill_id.startswith(EVOLUTION_PREFIX):
        skill_id = EVOLUTION_PREFIX + skill_id.replace("auto-", "")
    return f"{skill_id}-u{owner_user_id[-8:]}" if owner_user_id else skill_id


def _earned_stage(
    db,
    candidate,
    change: SkillChange,
    *,
    approver: str,
    force: bool,
    owner_user_id: Optional[str],
) -> Tuple[str, int]:
    """The stage and traffic share the candidate enters at; refuses one that may not be released."""
    if candidate.target_kind != "skill":
        raise ActivationError("unsupported_kind", f"暂不支持物化 {candidate.target_kind} 候选")
    if approver and approver == (candidate.proposer or ""):
        raise ActivationError("self_approval_forbidden", "生成者不能激活自己提出的候选")
    if not approver:
        raise ActivationError("approver_required", "激活必须署名")

    stage, traffic = policy.entry_stage(candidate, force=force, owner_user_id=owner_user_id)
    if stage == ACTIVE and not owner_user_id:
        policy.check_pace(db)

    if stage == ACTIVE and (change.manifest or {}).get("graph_conflict"):
        raise ActivationError(
            "graph_conflict_requires_review",
            f"L3 图谱证据存在冲突，禁止直接激活：{change.manifest.get('graph_conflicts')}",
        )
    return stage, traffic


def materialise_skill_candidate(
    candidate_id: str,
    *,
    approver: str,
    force: bool = False,
    owner_user_id: Optional[str] = None,
    tenant_id: str = "default",
) -> Dict[str, Any]:
    """Materialise an approved skill candidate into AdminSkill + EvolutionRelease."""
    with SessionLocal() as db:
        candidate = policy.lock_candidate(db, candidate_id)
        change = SkillChange.from_ir(candidate.ir)
        stage, traffic = _earned_stage(
            db, candidate, change, approver=approver, force=force, owner_user_id=owner_user_id
        )

        skill_id = _skill_id_for(candidate.target_asset_id, owner_user_id)
        previous = policy.capture_previous(db, skill_id)
        policy.check_releasable(db, candidate, "skill", skill_id)

        row, trial_id = _install_row(
            db, candidate, skill_id, previous, stage, approver=approver, owner_user_id=owner_user_id
        )

        candidate_scope = (candidate.ir or {}).get("scope") or {}
        scope_filter: Dict[str, Any] = {
            "level": candidate_scope.get("level") or "workspace",
            **(
                {"owner_user_id": owner_user_id}
                if owner_user_id
                else {"tenant_id": tenant_id or "default"}
            ),
        }
        now = utc_now()
        replayed = candidate.status in (REPLAY_PASSED, ACTIVE)
        release = EvolutionRelease(
            release_id=new_release_id(),
            candidate_id=candidate_id,
            target_kind="skill",
            target_asset_id=skill_id,
            stage=stage,
            traffic_percent=traffic,
            scope_filter=scope_filter,
            rollback_version_id=(previous or {}).get("version") or "",
            guardrails={
                "previous": previous,
                "completed_verification": ["replay"] if replayed else [],
                "proposer": candidate.proposer or "",
                **({TRIAL_KEY: trial_id} if trial_id else {}),
            },
            approved_by=approver,
            exposed_at=now if stage == ACTIVE else None,
        )
        db.add(release)
        if not owner_user_id and stage == ACTIVE:
            candidate.status = ACTIVE
        candidate.approved_by, candidate.approved_at = approver, now
        actor = f"evolution:{approver}"
        with version_context(db, source="evolution", actor=actor, source_ref=release.release_id):
            policy.commit_release(db)
        skill_store.changed()

        result = {
            "skill_id": skill_id,
            "release_id": release.release_id,
            "stage": stage,
            "traffic_percent": traffic,
            "scope": scope_filter,
            "exposed_to": (
                f"only {owner_user_id}"
                if owner_user_id
                else ("all users in scope" if stage == ACTIVE else "nobody (shadow)")
            ),
            "tools": list(row.allowed_tools or []),
            "version": row.version,
            "replaced_previous": previous is not None,
        }
        candidate_owner = str(candidate_scope.get("user_id") or "")
        pack_id = str(candidate.evidence_pack_id or "")
        logger.info(
            "[activation] materialised %s from %s at %s/%d%% (tools=%s written=%s)",
            skill_id,
            candidate_id,
            stage,
            traffic,
            result["tools"],
            change.document is not None,
        )

    owner_of = {
        ref: owner_user_id or owner or candidate_owner
        for ref, owner in change.source_memories.items()
    }
    result["demoted_memories"] = _demote_sources(candidate_id, skill_id, owner_of)
    result["lineage_links"] = _record_lineage(candidate_id, pack_id, skill_id, result["version"])
    return result


def _install_row(
    db,
    candidate,
    skill_id: str,
    previous: Optional[Dict[str, Any]],
    stage: str,
    *,
    approver: str,
    owner_user_id: Optional[str],
):
    """``(skill row, trial id)``; the trial id is empty unless the row stands beside a live one."""
    # An upgrade that still has to prove itself lives in a row of its own, so everyone outside
    # the trial keeps the version that is live. It replaces that version when it goes active.
    trial_id = f"{skill_id}{TRIAL_SUFFIX}" if previous is not None and stage != ACTIVE else ""
    row_id = trial_id or skill_id
    fields = skill_fields(candidate, row_id, previous, personal=bool(owner_user_id))
    if trial_id:
        fields["is_enabled"] = False  # the first canary step enables it
    if skill_store.get_row(db, row_id) is None:
        fields["created_by"] = f"evolution:{approver}"
    row, _ = skill_store.put(db, row_id, owner=owner_user_id or None, fields=fields, check=False)
    return row, trial_id


def _demote_sources(candidate_id: str, skill_id: str, owner_of: Dict[str, str]) -> List[str]:
    """Down-weight the memories the skill was compiled from; returns the refs that changed."""
    by_owner: Dict[str, List[str]] = {}
    for ref, owner in owner_of.items():
        if owner:
            by_owner.setdefault(owner, []).append(ref)
    demoted: List[str] = []
    for owner, refs in by_owner.items():
        outcome = memory_ops.demote_promoted_memories(
            candidate_id=candidate_id, user_id=owner, memory_refs=refs, skill_id=skill_id
        )
        demoted.extend(op["memory_ref"] for op in outcome.get("applied", []))
    return demoted


def _record_lineage(candidate_id: str, pack_id: str, skill_id: str, version: str) -> int:
    pack = lineage.load_evidence_pack(pack_id)
    if pack is None:
        return 0
    edges = lineage.links_for_skill(pack, skill_id=skill_id, skill_version=version)
    return len(lineage.record_links(edges, candidate_id=candidate_id))
