"""Generate orchestration proposals: tool convergence, skill combination, and sub-agent derivation."""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from core.evolution.profiles.agent_profile import AgentProfile

logger = logging.getLogger(__name__)

_MIN_TASK_TYPE_SUPPORT = 8
_MIN_EPISODES_FOR_TOOL_CONVERGENCE = 200
_MIN_TOOLS_AFTER_CONVERGENCE = 3
_MAX_CONVERGENCE_FRACTION = 0.34
_CATCH_ALL_TASK_TYPES = frozenset({"chat", "", "unknown", "default"})
_CO_OCCURRENCE_RATIO = 0.6
_MIN_CO_OCCURRENCE = 4
_SUBAGENT_MIN_STEPS = 6
_SUBAGENT_MIN_OCCURRENCES = 4
_SUBAGENT_MAX_TOOL_OVERLAP = 0.4
_SUBAGENT_MIN_STALL_RATE = 0.25


@dataclass
class OrchestrationProposal:
    """A proposed change to how a task type is assembled."""

    kind: str
    task_type: str
    rationale: str
    payload: Dict[str, Any] = field(default_factory=dict)
    evidence_refs: List[str] = field(default_factory=list)
    support: int = 0

    @property
    def asset_id(self) -> str:
        seed = f"{self.kind}|{self.task_type}|{sorted(self.payload.items())!r}"
        return "auto-orc-" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]


@dataclass
class SubagentProposal:
    """A proposed sub-agent and the route hint that sends work to it."""

    name: str
    responsibility: str
    required_skills: List[str]
    tools_allowlist: List[str]
    task_types: List[str]
    route_hint: str
    rationale: str
    evidence_refs: List[str] = field(default_factory=list)
    support: int = 0

    @property
    def agent_id(self) -> str:
        seed = f"subagent|{self.name}|{sorted(self.tools_allowlist)!r}"
        return "auto-agent-" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "agent_id": self.agent_id,
            "name": self.name,
            "responsibility": self.responsibility,
            "required_skills": list(self.required_skills),
            "tools_allowlist": list(self.tools_allowlist),
            "task_types": list(self.task_types),
            "route_hint": self.route_hint,
            "rationale": self.rationale,
            "support": self.support,
            "evidence_refs": self.evidence_refs[:20],
            "may_delegate": False,
        }


def converge_tools(
    views: Sequence[Dict[str, Any]], *, offered_tools: Dict[str, List[str]]
) -> List[OrchestrationProposal]:
    """Narrow each task type's tool allowlist to what it demonstrably uses."""
    used: Dict[str, Set[str]] = {}
    counts: Dict[str, int] = {}
    evidence: Dict[str, List[str]] = {}
    for view in views:
        tt = str(view.get("task_type") or "chat")
        counts[tt] = counts.get(tt, 0) + 1
        used.setdefault(tt, set()).update(str(t) for t in (view.get("tool_sequence") or []))
        evidence.setdefault(tt, []).append(str(view.get("episode_id") or ""))

    proposals: List[OrchestrationProposal] = []
    for tt, episodes in counts.items():
        if tt in _CATCH_ALL_TASK_TYPES or episodes < _MIN_EPISODES_FOR_TOOL_CONVERGENCE:
            continue
        offered = [str(t) for t in (offered_tools.get(tt) or [])]
        if not offered:
            continue
        actually_used = used.get(tt, set())
        keep = [t for t in offered if t in actually_used]
        dropped = [t for t in offered if t not in actually_used]
        if not dropped or len(keep) < _MIN_TOOLS_AFTER_CONVERGENCE:
            continue
        if len(dropped) > max(1, int(len(offered) * _MAX_CONVERGENCE_FRACTION)):
            logger.info(
                "[orchestration-gen] %s: %d/%d tools unused — too large a cut to propose in one step, skipping",
                tt,
                len(dropped),
                len(offered),
            )
            continue
        proposals.append(
            OrchestrationProposal(
                kind="tool_convergence",
                task_type=tt,
                support=episodes,
                rationale=f"{tt} 类任务的 {episodes} 条执行中，{len(dropped)} 个工具一次都没被用过——每个无关工具都是一次可能走错的分支",
                payload={"tool_allowlist": keep, "dropped": dropped},
                evidence_refs=evidence.get(tt, [])[:20],
            )
        )
    return proposals


def converge_skills(views: Sequence[Dict[str, Any]]) -> List[OrchestrationProposal]:
    """Skills consistently opened together on one task type become its default skill set."""
    by_type_total: Dict[str, int] = {}
    by_type_skill: Dict[str, Dict[str, int]] = {}
    evidence: Dict[str, List[str]] = {}
    for view in views:
        tt = str(view.get("task_type") or "chat")
        by_type_total[tt] = by_type_total.get(tt, 0) + 1
        bucket = by_type_skill.setdefault(tt, {})
        for opened in view.get("skills_opened") or []:
            if sid := str(opened.get("skill_id") or ""):
                bucket[sid] = bucket.get(sid, 0) + 1
        evidence.setdefault(tt, []).append(str(view.get("episode_id") or ""))

    proposals: List[OrchestrationProposal] = []
    for tt, total in by_type_total.items():
        if total < _MIN_TASK_TYPE_SUPPORT:
            continue
        frequent = sorted(
            sid
            for sid, hits in by_type_skill.get(tt, {}).items()
            if hits >= _MIN_CO_OCCURRENCE and hits / total >= _CO_OCCURRENCE_RATIO
        )
        if len(frequent) < 2:
            continue
        proposals.append(
            OrchestrationProposal(
                kind="skill_combination",
                task_type=tt,
                support=total,
                rationale=f"{tt} 类任务中，{len(frequent)} 个技能在 {_CO_OCCURRENCE_RATIO:.0%} 以上的执行里被同时打开——这组能力应当固化为该类任务的默认组合，而不是每次重新挑",
                payload={"skill_ids": frequent},
                evidence_refs=evidence.get(tt, [])[:20],
            )
        )
    return proposals


def _tool_overlap(a: Sequence[str], b: Sequence[str]) -> float:
    set_a, set_b = set(a), set(b)
    return len(set_a & set_b) / len(set_a | set_b) if (set_a and set_b) else 0.0


def derive_subagents(
    *,
    skill_segments: Sequence[Dict[str, Any]],
    parent_tools: Sequence[str],
) -> List[SubagentProposal]:
    """Derive sub-agent proposals for long, tool-divergent, stalling segments."""
    parent = {str(t) for t in parent_tools}
    proposals: List[SubagentProposal] = []
    for segment in skill_segments:
        occurrences = int(segment.get("occurrences") or 0)
        steps = int(segment.get("steps") or 0)
        tools = [str(t) for t in (segment.get("tools") or [])]
        stalled = int(segment.get("stalled") or 0)
        if occurrences < _SUBAGENT_MIN_OCCURRENCES or steps < _SUBAGENT_MIN_STEPS or not tools:
            continue
        if outside := sorted(set(tools) - parent):
            logger.info(
                "[orchestration-gen] segment %s skipped: tools outside parent grant %s",
                segment.get("skill_id"),
                outside,
            )
            continue
        overlap = _tool_overlap(tools, parent)
        stall_rate = stalled / occurrences
        if overlap > _SUBAGENT_MAX_TOOL_OVERLAP or stall_rate < _SUBAGENT_MIN_STALL_RATE:
            continue
        task_types = [str(t) for t in (segment.get("task_types") or [])]
        name = str(segment.get("name") or segment.get("skill_id") or "").strip()
        if not name:
            continue
        proposals.append(
            SubagentProposal(
                name=name,
                responsibility=str(segment.get("responsibility") or "")[:400]
                or f"独立承担 {name} 这段工作，只返回结论",
                required_skills=[str(segment["skill_id"])] if segment.get("skill_id") else [],
                tools_allowlist=sorted(set(tools)),
                task_types=task_types,
                route_hint=f"当任务属于 {'、'.join(task_types) or '该类场景'} 且需要{name} 这段工作时，派给子智能体处理，只取回结论",
                rationale=f"该段工作重复出现 {occurrences} 次、平均 {steps} 步，工具集与主体重合度仅 {overlap:.0%}，且 {stall_rate:.0%} 的执行中主体在此处停滞——独立上下文可以同时收窄授权并腾出主上下文",
                evidence_refs=[str(e) for e in (segment.get("episode_ids") or [])][:20],
                support=occurrences,
            )
        )
    return proposals


def segments_from_views(views: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Derive recurring work segments from tool calls following each skill open."""
    segments: Dict[str, Dict[str, Any]] = {}
    for view in views:
        tt, stalled, ep_id = (
            str(view.get("task_type") or "chat"),
            bool(view.get("stalled")),
            str(view.get("episode_id") or ""),
        )
        for opened in view.get("skills_opened") or []:
            if not (skill_id := str(opened.get("skill_id") or "")):
                continue
            after = [str(t) for t in (opened.get("tools_after_open") or [])]
            entry = segments.setdefault(
                skill_id,
                {
                    "skill_id": skill_id,
                    "name": str(opened.get("display_name") or skill_id),
                    "responsibility": str(opened.get("description") or ""),
                    "tools": [],
                    "steps": 0,
                    "occurrences": 0,
                    "task_types": [],
                    "stalled": 0,
                    "episode_ids": [],
                },
            )
            entry["occurrences"] += 1
            entry["steps"] = max(entry["steps"], len(after))
            for tool in after:
                if tool not in entry["tools"]:
                    entry["tools"].append(tool)
            if tt not in entry["task_types"]:
                entry["task_types"].append(tt)
            if stalled:
                entry["stalled"] += 1
            if ep_id:
                entry["episode_ids"].append(ep_id)
    return list(segments.values())


def profile_from_proposals(
    proposals: Sequence[OrchestrationProposal],
    *,
    task_type: str,
    base,
    scope: Optional[Dict[str, str]] = None,
):
    """Fold one task type's proposals into a single candidate AgentProfile."""

    merged = AgentProfile.from_dict(base.to_dict())
    merged.profile_id = f"auto-{task_type}"
    merged.task_types = [task_type]
    merged.scope = dict(scope or {})
    version_seed: List[str] = []
    for p in proposals:
        if p.task_type != task_type:
            continue
        if p.kind == "tool_convergence":
            merged.tool_allowlist = list(p.payload.get("tool_allowlist") or [])
        elif p.kind == "skill_combination":
            merged.skill_ids = list(p.payload.get("skill_ids") or [])
        version_seed.append(p.asset_id)
    merged.version = (
        "v" + hashlib.sha256("|".join(sorted(version_seed)).encode("utf-8")).hexdigest()[:8]
    )
    return merged


def generate_orchestration_proposals(
    views: Sequence[Dict[str, Any]],
    *,
    offered_tools: Dict[str, List[str]],
    parent_tools: Sequence[str],
) -> Tuple[List[OrchestrationProposal], List[SubagentProposal]]:
    """Produce all supported orchestration and sub-agent proposals for ``views``."""
    proposals = converge_tools(views, offered_tools=offered_tools) + converge_skills(views)
    subagents = derive_subagents(
        skill_segments=segments_from_views(views), parent_tools=parent_tools
    )
    return proposals, subagents
