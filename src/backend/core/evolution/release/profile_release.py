"""Publish approved agent profiles and sub-agents."""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from core.capabilities.catalog.switches import get_enabled_ids
from core.evolution.constants import ACTIVE, REL_ASSEMBLED_INTO, SHADOW, TARGET_KIND
from core.evolution.evidence import lineage
from core.evolution.profiles.agent_profile import AgentProfile, validate_profile
from core.evolution.release import policy
from core.evolution.release.policy import ActivationError
from core.evolution.release.stages import new_release_id
from core.evolution.release.undo import governs_same_runs
from core.foundation.db.engine import SessionLocal
from core.foundation.db.models import UserAgent
from core.foundation.db.models.evolution import EvolutionAgentProfile, EvolutionRelease
from core.foundation.infra.time import utc_now

logger = logging.getLogger(__name__)


def _load_candidate_for_release(
    db: Any, candidate_id: str, approver: str, expected_kind: str, kind_label: str
) -> Any:
    if not approver:
        raise ActivationError("approver_required", "激活必须署名")
    candidate = policy.lock_candidate(db, candidate_id)
    if candidate.target_kind != expected_kind:
        raise ActivationError(
            "unsupported_kind", f"该入口只处理{kind_label}候选，收到 {candidate.target_kind}"
        )
    if approver == (candidate.proposer or ""):
        raise ActivationError("self_approval_forbidden", "生成者不能激活自己提出的候选")
    if policy.is_frozen(db):
        raise ActivationError("layer_frozen", "进化已被全局冻结")
    return candidate


def _change_with(candidate: Any, key: str) -> Dict[str, Any]:
    """The candidate's first change that names ``key``."""
    return next((c for c in (candidate.ir.get("changes") or []) if c.get(key)), {})


def _enabled_base_tools() -> List[str]:
    return [str(t) for t in get_enabled_ids("tools")] + [str(t) for t in get_enabled_ids("mcp")]


def _previous_state(previous: Optional[EvolutionAgentProfile]) -> Dict[str, Any]:
    """What an undo puts back, as release guardrails."""
    if previous is None:
        return {"previous": None}
    return {
        # The columns win over the payload wherever a profile is read, so they are what was in force.
        "previous": {
            **previous.payload,
            "version": previous.version,
            "task_types": list(previous.task_types or []),
            "scope": dict(previous.scope or {}),
        },
        "previous_active": bool(previous.is_active),
        "previous_candidate_id": previous.candidate_id,
    }


def _displace_rivals(db: Any, profile: AgentProfile) -> List[str]:
    """Switch off the other active profiles that govern the same runs; returns their ids."""
    displaced: List[str] = []
    active = db.query(EvolutionAgentProfile).filter(EvolutionAgentProfile.is_active.is_(True))
    for row in active.all():
        if row.profile_id != profile.profile_id and governs_same_runs(
            row, task_types=profile.task_types, scope=profile.scope
        ):
            row.is_active = False
            displaced.append(row.profile_id)
    return displaced


def materialise_profile_candidate(
    candidate_id: str, *, approver: str, tenant_id: str = "default"
) -> Dict[str, Any]:
    """Publish an approved agent profile and record its release row."""
    with SessionLocal() as db:
        candidate = _load_candidate_for_release(db, candidate_id, approver, TARGET_KIND, "编排")
        payload = _change_with(candidate, "profile").get("profile")
        if not isinstance(payload, dict) or not payload:
            raise ActivationError("no_profile_payload", "候选未携带 profile 定义")

        profile = AgentProfile.from_dict(payload)
        profile.scope = {**(profile.scope or {}), "tenant_id": tenant_id or "default"}
        ok, problems = validate_profile(profile, base_tools=_enabled_base_tools())
        if not ok:
            raise ActivationError("profile_invalid", f"编排定义未通过校验: {problems}")

        policy.check_releasable(db, candidate, TARGET_KIND, profile.profile_id)
        previous = db.get(EvolutionAgentProfile, profile.profile_id, with_for_update=True)
        before = _previous_state(previous)
        displaced = _displace_rivals(db, profile)

        row = previous or EvolutionAgentProfile(profile_id=profile.profile_id)
        row.version = profile.version
        row.task_types = list(profile.task_types)
        row.scope = dict(profile.scope)
        row.payload = profile.to_dict()
        row.candidate_id = candidate_id
        row.is_active = True
        row.created_by = f"evolution:{approver}"
        if previous is None:
            db.add(row)

        now = utc_now()
        release = EvolutionRelease(
            release_id=new_release_id(),
            candidate_id=candidate_id,
            target_kind=TARGET_KIND,
            target_asset_id=profile.profile_id,
            stage=ACTIVE,
            traffic_percent=100,
            scope_filter=dict(profile.scope),
            guardrails={
                **before,
                "displaced_profiles": displaced,
                "proposer": candidate.proposer or "",
            },
            rollback_version_id=(before["previous"] or {}).get("version") or "builtin",
            approved_by=approver,
            exposed_at=now,
        )
        db.add(release)
        candidate.status = ACTIVE
        candidate.approved_by, candidate.approved_at = approver, now
        db.commit()
        release_id = release.release_id

    target = f"{profile.profile_id}@{profile.version}"
    lineage.record_links(
        [
            ("skill", str(skill_id), REL_ASSEMBLED_INTO, "agent_profile", target)
            for skill_id in profile.skill_ids
        ],
        candidate_id=candidate_id,
    )
    logger.info(
        "[activation] profile %s active for %s (tools=%s skills=%s)",
        profile.profile_id,
        profile.task_types or ["*"],
        "narrowed" if profile.tool_allowlist is not None else "unchanged",
        len(profile.skill_ids),
    )
    return {
        "profile_id": profile.profile_id,
        "release_id": release_id,
        "task_types": list(profile.task_types),
        "scope": dict(profile.scope),
        "tool_allowlist": profile.tool_allowlist,
        "skill_ids": list(profile.skill_ids),
        "replaced_previous": before["previous"] is not None,
    }


def _subagent_row(
    spec: Dict[str, Any], *, tools: List[str], owner_user_id: Optional[str], candidate_id: str
) -> UserAgent:
    responsibility = str(spec.get("responsibility") or "")
    return UserAgent(
        agent_id=str(spec["agent_id"]),
        owner_type="user" if owner_user_id else "admin",
        user_id=owner_user_id,
        name=str(spec.get("name") or spec["agent_id"])[:255],
        description=responsibility[:2000],
        system_prompt=responsibility,
        skill_ids=[str(s) for s in (spec.get("required_skills") or [])],
        mcp_server_ids=tools,
        kb_ids=[],
        plugin_ids=[],
        max_iters=12,
        timeout=int(spec.get("timeout") or 180),
        is_enabled=False,
        extra_config={
            "origin": "evolution",
            "candidate_id": candidate_id,
            "route_hint": str(spec.get("route_hint") or ""),
            "task_types": [str(t) for t in (spec.get("task_types") or [])],
            "tools_allowlist": tools,
            "may_delegate": False,
        },
    )


def materialise_subagent_candidate(
    candidate_id: str, *, approver: str, owner_user_id: Optional[str] = None
) -> Dict[str, Any]:
    """Create an approved sub-agent (disabled until its route is reviewed separately)."""
    with SessionLocal() as db:
        candidate = _load_candidate_for_release(db, candidate_id, approver, "subagent", "子智能体")
        spec = _change_with(candidate, "agent_id")
        if not spec:
            raise ActivationError("no_subagent_payload", "候选未携带子智能体定义")

        tools = sorted({str(t) for t in (spec.get("tools_allowlist") or [])})
        if widened := sorted(set(tools) - set(_enabled_base_tools())):
            raise ActivationError("tool_escalation", f"子智能体工具集超出主体授权: {widened}")
        if spec.get("may_delegate"):
            raise ActivationError("subagent_nesting", "子智能体不得再派生子智能体")

        agent_id = str(spec["agent_id"])
        if db.get(UserAgent, agent_id) is not None:
            raise ActivationError("agent_exists", f"子智能体已存在: {agent_id}")

        db.add(
            _subagent_row(spec, tools=tools, owner_user_id=owner_user_id, candidate_id=candidate_id)
        )
        release = EvolutionRelease(
            release_id=new_release_id(),
            candidate_id=candidate_id,
            target_kind="subagent",
            target_asset_id=agent_id,
            stage=SHADOW,
            traffic_percent=0,
            scope_filter={"owner_user_id": owner_user_id} if owner_user_id else {},
            guardrails={"proposer": candidate.proposer or "", "route_pending": True},
            rollback_version_id="v0",
            approved_by=approver,
        )
        db.add(release)
        candidate.approved_by, candidate.approved_at = approver, utc_now()
        db.commit()

        logger.info(
            "[activation] subagent %s created (disabled, route pending) tools=%s", agent_id, tools
        )
        return {
            "agent_id": agent_id,
            "release_id": release.release_id,
            "stage": SHADOW,
            "is_enabled": False,
            "tools_allowlist": tools,
            "route_hint": str(spec.get("route_hint") or ""),
            "next_step": "路由句需作为提示词候选单独审批后，子智能体才会被启用",
        }
