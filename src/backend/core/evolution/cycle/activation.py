"""Materialise an approved skill candidate at the release stage it has earned."""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from core.db.engine import SessionLocal
from core.evolution.constants import EVOLUTION_PREFIX, MANIFEST_FILE, TRIAL_KEY, TRIAL_SUFFIX
from core.evolution.cycle import activation_policy, activation_types, skill_document

EVOLUTION_TAG = "evolved"

logger = logging.getLogger(__name__)


def _extract_ir_fields(changes: List[Dict[str, Any]]):
    tools: List[str] = []
    constraints: List[Dict[str, Any]] = []
    document: Optional[Dict[str, Any]] = None
    manifest: Optional[Dict[str, Any]] = None
    source_memories: Dict[str, str] = {}
    for change in changes:
        if isinstance(seq := change.get("tool_sequence"), list) and seq and not tools:
            tools = [str(t) for t in seq]
        if isinstance(rules := change.get("ordering_constraints"), list) and rules:
            constraints = rules
        if isinstance(written := change.get("document"), dict) and written.get("content"):
            document = written
        if isinstance(declared := change.get("manifest"), dict) and declared:
            manifest = declared
        for item in change.get("source_memories") or []:
            if isinstance(item, dict) and item.get("ref"):
                source_memories[str(item["ref"])] = str(item.get("user_id") or "")
    return tools, constraints, document, manifest, source_memories


def _build_skill_content(candidate, skill_id: str, tools: List[str], constraints: List[Dict[str, Any]], document: Optional[Dict[str, Any]]):
    evidence_count = len(candidate.evidence_refs or [])
    if document is not None:
        from core.evolution.generators.skill_drafting import render_skill_markdown, validate_draft

        tools = [str(t) for t in (document.get("allowed_tools") or [])]
        display_name, description = str(document.get("display_name") or ""), str(document.get("description") or "")
        body = skill_document.body_of(str(document.get("content") or ""))
        if violations := validate_draft(skill_id=skill_id, display_name=display_name, description=description, body=body, allowed_tools=tools):
            raise activation_types.ActivationError("draft_failed_validation", f"技能正文未通过机器校验，拒绝物化: {violations}")
        content = render_skill_markdown(
            skill_id=skill_id, display_name=display_name, description=description,
            body=body, support=evidence_count, rationale=candidate.hypothesis or "",
        )
        return tools, display_name, description, content

    rules_only = not tools and bool(constraints)
    if rules_only:
        tools = skill_document.tools_from_constraints(constraints)
    if not tools:
        raise activation_types.ActivationError("no_tool_sequence", "候选既未声明工具顺序、也未携带顺序约束，无法物化")
    display_name = skill_document.skill_label(tools, rules_only=rules_only)
    description = skill_document.skill_description(tools, constraints, rules_only=rules_only)
    content = skill_document.skill_markdown(
        skill_id=skill_id, label=display_name, description=description, tools=tools,
        evidence=evidence_count, constraints=constraints, rationale=candidate.hypothesis or "", rules_only=rules_only,
    )
    return tools, display_name, description, content


def skill_fields(
    candidate, skill_id: str, previous: Optional[Dict[str, Any]], *, personal: bool = False
) -> Dict[str, Any]:
    """The columns of the skill row ``skill_id`` this candidate describes, on top of ``previous``."""
    tools, constraints, document, manifest, _ = _extract_ir_fields((candidate.ir or {}).get("changes") or [])
    tools, display_name, description, content = _build_skill_content(candidate, skill_id, tools, constraints, document)
    extra_files = {
        **(previous or {}).get("extra_files", {}),
        "tool_sequence.json": activation_policy.json(tools),
        "ordering_constraints.json": activation_policy.json(constraints),
    }
    if manifest:
        extra_files[MANIFEST_FILE] = activation_policy.json({
            **manifest, "scope": "personal" if personal else str(manifest.get("scope") or "workspace"),
        })
    return {
        "skill_content": content, "display_name": display_name, "description": description,
        "version": activation_policy.next_version(previous),
        "tags": sorted(set((previous or {}).get("tags", [])) | {EVOLUTION_TAG}),
        "extra_files": extra_files, "allowed_tools": tools, "is_enabled": True,
    }


def materialise_skill_candidate(
    candidate_id: str,
    *,
    approver: str,
    force: bool = False,
    owner_user_id: Optional[str] = None,
    tenant_id: str = "default",
) -> Dict[str, Any]:
    """Materialise an approved skill candidate into AdminSkill + EvolutionRelease."""
    from core.capabilities.skills.store import write as skill_store
    from core.capabilities.skills.versions import version_context
    from core.db.models.evolution import EvolutionCandidate, EvolutionRelease
    from core.evolution.constants import ACTIVE, REPLAY_PASSED
    from core.evolution.cycle.release import new_release_id

    with SessionLocal() as db:
        candidate = activation_policy.lock_candidate(db, candidate_id)
        if candidate.target_kind != "skill":
            raise activation_types.ActivationError("unsupported_kind", f"暂不支持物化 {candidate.target_kind} 候选")
        if approver and approver == (candidate.proposer or ""):
            raise activation_types.ActivationError("self_approval_forbidden", "生成者不能激活自己提出的候选")
        if not approver:
            raise activation_types.ActivationError("approver_required", "激活必须署名")

        stage, traffic = activation_policy.entry_stage(candidate, force=force, owner_user_id=owner_user_id)
        if stage == ACTIVE and not owner_user_id:
            activation_policy.check_pace(db)

        ir = candidate.ir or {}
        _, _, document, manifest, source_memories = _extract_ir_fields(ir.get("changes") or [])
        if manifest and manifest.get("graph_conflict") and stage == ACTIVE:
            raise activation_types.ActivationError(
                "graph_conflict_requires_review", f"L3 图谱证据存在冲突，禁止直接激活：{manifest.get('graph_conflicts')}",
            )

        skill_id = candidate.target_asset_id
        if not skill_id.startswith(EVOLUTION_PREFIX):
            skill_id = EVOLUTION_PREFIX + skill_id.replace("auto-", "")
        if owner_user_id:
            skill_id = f"{skill_id}-u{owner_user_id[-8:]}"

        previous = activation_policy.capture_previous(db, skill_id)
        activation_policy.check_releasable(db, candidate, "skill", skill_id)

        # An upgrade that still has to prove itself lives in a row of its own, so everyone outside
        # the trial keeps the version that is live. It replaces that version when it goes active.
        trial_id = f"{skill_id}{TRIAL_SUFFIX}" if previous is not None and stage != ACTIVE else ""
        row_id = trial_id or skill_id
        fields = skill_fields(candidate, row_id, previous, personal=bool(owner_user_id))
        tools = fields["allowed_tools"]
        if trial_id:
            fields["is_enabled"] = False  # the first canary step enables it
        if skill_store.get_row(db, row_id) is None:
            fields["created_by"] = f"evolution:{approver}"
        row, _ = skill_store.put(db, row_id, owner=owner_user_id or None, fields=fields, check=False)

        scope_filter: Dict[str, Any] = {"level": (ir.get("scope") or {}).get("level") or "workspace"}
        scope_filter["owner_user_id" if owner_user_id else "tenant_id"] = owner_user_id or (tenant_id or "default")

        release = EvolutionRelease(
            release_id=new_release_id(), candidate_id=candidate_id, target_kind="skill",
            target_asset_id=skill_id, stage=stage, traffic_percent=traffic, scope_filter=scope_filter,
            rollback_version_id=(previous or {}).get("version") or "",
            guardrails={
                "previous": previous,
                "completed_verification": ["replay"] if candidate.status in (REPLAY_PASSED, ACTIVE) else [],
                "proposer": candidate.proposer or "",
                **({TRIAL_KEY: trial_id} if trial_id else {}),
            },
            approved_by=approver, exposed_at=datetime.now(timezone.utc) if stage == ACTIVE else None,
        )
        db.add(release)
        if not owner_user_id and stage == ACTIVE:
            candidate.status = ACTIVE
        candidate.approved_by, candidate.approved_at = approver, datetime.now(timezone.utc)
        with version_context(db, source="evolution", actor=f"evolution:{approver}", source_ref=release.release_id):
            activation_policy.commit_release(db)
        skill_store.changed()

        release_id, new_version = release.release_id, row.version
        candidate_owner = str((ir.get("scope") or {}).get("user_id") or "")
        logger.info("[activation] materialised %s from %s at %s/%d%% (tools=%s written=%s)", skill_id, candidate_id, stage, traffic, tools, document is not None)

    demoted: List[str] = []
    if source_memories:
        from core.evolution.generators.memory_apply import demote_promoted_memories

        by_owner: Dict[str, List[str]] = {}
        for ref, owner in source_memories.items():
            if resolved := (owner_user_id or owner or candidate_owner):
                by_owner.setdefault(resolved, []).append(ref)
        for owner, refs in by_owner.items():
            outcome = demote_promoted_memories(candidate_id=candidate_id, user_id=owner, memory_refs=refs, skill_id=skill_id)
            demoted.extend(op["memory_ref"] for op in outcome.get("applied", []))

    lineage_written = 0
    try:
        from core.evolution.evidence import lineage

        with SessionLocal() as db:
            pack_id = str(getattr(db.get(EvolutionCandidate, candidate_id), "evidence_pack_id", "") or "")
        if pack_id and (pack := lineage.load_evidence_pack(pack_id)) is not None:
            lineage_written = len(lineage.record_links(
                lineage.links_for_skill(pack, skill_id=skill_id, skill_version=new_version), candidate_id=candidate_id,
            ))
    except Exception as exc:  # noqa: BLE001
        logger.debug("[activation] lineage recording skipped: %s", exc)

    return {
        "skill_id": skill_id, "release_id": release_id, "stage": stage, "traffic_percent": traffic,
        "scope": scope_filter, "demoted_memories": demoted, "lineage_links": lineage_written,
        "exposed_to": (
            "all users in scope" if stage == ACTIVE and not owner_user_id
            else (f"only {owner_user_id}" if owner_user_id else "nobody (shadow)")
        ),
        "tools": tools, "version": new_version, "replaced_previous": previous is not None,
    }
