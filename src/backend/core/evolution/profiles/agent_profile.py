"""Agent profiles: one ReAct configuration expressed as data, with validation."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.evolution.constants import (
    ACTION_CHANGE_STRATEGY,
    ACTION_ESCALATE,
    ACTION_NARROW_SCOPE,
    ALLOWED_ACTIONS,
    ALLOWED_SIGNALS,
    SIGNAL_BUDGET_LOW,
    SIGNAL_NO_PROGRESS,
    SIGNAL_REPEATED_ACTIONS,
    SIGNAL_TOOL_ERROR_STREAK,
)

MIN_BUDGET_MULTIPLIER = 0.25
MAX_BUDGET_MULTIPLIER = 3.0
MIN_REACT_TURNS = 3
MAX_REACT_TURNS = 80
UNBOUNDED_REACT_TURNS = 0
MIN_MEMORY_BUDGET_MS = 100
MAX_MEMORY_BUDGET_MS = 5000
MIN_LOOP_ATTEMPTS = 2
MAX_LOOP_ATTEMPTS = 20


@dataclass
class InterventionRule:
    """signal → threshold → action."""

    signal: str
    threshold: int
    action: str
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "InterventionRule":
        return cls(
            signal=str(raw.get("signal") or ""),
            threshold=int(raw.get("threshold") or 0),
            action=str(raw.get("action") or ""),
            note=str(raw.get("note") or ""),
        )


@dataclass
class SubagentRoute:
    """Delegate a matching sub-task to a separate sub-agent."""

    agent_id: str
    when: str = ""
    task_types: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "SubagentRoute":
        return cls(
            agent_id=str(raw.get("agent_id") or ""),
            when=str(raw.get("when") or ""),
            task_types=[str(t) for t in (raw.get("task_types") or [])],
        )


@dataclass
class AgentProfile:
    """One assembled ReAct configuration, as data."""

    profile_id: str = "builtin"
    version: str = "v0"
    task_types: List[str] = field(default_factory=list)
    scope: Dict[str, str] = field(default_factory=dict)
    prompt_fragments: List[str] = field(default_factory=list)
    tool_allowlist: Optional[List[str]] = None
    skill_ids: List[str] = field(default_factory=list)
    subagent_routes: List[SubagentRoute] = field(default_factory=list)
    memory_budget_ms: int = 600
    max_react_turns: int = UNBOUNDED_REACT_TURNS
    budget_multiplier: float = 1.0
    reviewer_checkpoints: List[str] = field(default_factory=list)
    intervention_rules: List[InterventionRule] = field(default_factory=list)
    loop_max_attempts_per_requirement: int = 6
    loop_strategy_change_after: int = 2

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "AgentProfile":
        allowlist = raw.get("tool_allowlist", None)
        return cls(
            profile_id=str(raw.get("profile_id") or "builtin"),
            version=str(raw.get("version") or "v0"),
            task_types=[str(t) for t in (raw.get("task_types") or [])],
            scope=dict(raw.get("scope") or {}),
            prompt_fragments=[str(f) for f in (raw.get("prompt_fragments") or [])],
            tool_allowlist=None if allowlist is None else [str(t) for t in allowlist],
            skill_ids=[str(s) for s in (raw.get("skill_ids") or [])],
            subagent_routes=[SubagentRoute.from_dict(r) for r in (raw.get("subagent_routes") or [])],
            memory_budget_ms=int(raw.get("memory_budget_ms") or 600),
            max_react_turns=int(raw.get("max_react_turns") or UNBOUNDED_REACT_TURNS),
            budget_multiplier=float(raw.get("budget_multiplier") or 1.0),
            reviewer_checkpoints=[str(c) for c in (raw.get("reviewer_checkpoints") or [])],
            intervention_rules=[InterventionRule.from_dict(r) for r in (raw.get("intervention_rules") or [])],
            loop_max_attempts_per_requirement=int(raw.get("loop_max_attempts_per_requirement") or 6),
            loop_strategy_change_after=int(raw.get("loop_strategy_change_after") or 2),
        )

    def applies_to(self, task_type: str) -> bool:
        return not self.task_types or str(task_type or "chat") in self.task_types


def builtin_profile() -> AgentProfile:
    """Return the deployment default profile."""
    return AgentProfile(
        profile_id="builtin",
        version="v0",
        tool_allowlist=None,
        memory_budget_ms=600,
        max_react_turns=UNBOUNDED_REACT_TURNS,
        budget_multiplier=1.0,
        loop_max_attempts_per_requirement=6,
        loop_strategy_change_after=2,
        intervention_rules=[
            InterventionRule(SIGNAL_NO_PROGRESS, 2, ACTION_CHANGE_STRATEGY),
            InterventionRule(SIGNAL_REPEATED_ACTIONS, 3, ACTION_NARROW_SCOPE),
            InterventionRule(SIGNAL_TOOL_ERROR_STREAK, 3, ACTION_CHANGE_STRATEGY),
            InterventionRule(SIGNAL_BUDGET_LOW, 1, ACTION_ESCALATE),
        ],
    )


def validate_profile(
    profile: AgentProfile,
    *,
    base_tools: Optional[Sequence[str]] = None,
    known_skill_ids: Optional[Sequence[str]] = None,
    known_agent_ids: Optional[Sequence[str]] = None,
) -> Tuple[bool, List[str]]:
    """Validate structure, bounds, and narrow-only tool authority."""
    problems: List[str] = []

    if not profile.profile_id:
        problems.append("profile_id 不能为空")
    if profile.tool_allowlist is not None and base_tools is not None:
        widened = sorted(set(profile.tool_allowlist) - set(base_tools))
        if widened:
            problems.append(f"工具授权越界（只允许收敛，不允许扩权）: {widened}")
    if known_skill_ids is not None:
        unknown = sorted(set(profile.skill_ids) - set(known_skill_ids))
        if unknown:
            problems.append(f"引用了不存在的技能: {unknown}")

    seen_agents = set()
    known_agents = set(known_agent_ids) if known_agent_ids is not None else None
    for route in profile.subagent_routes:
        if not route.agent_id:
            problems.append("子智能体路由缺少 agent_id")
            continue
        if route.agent_id in seen_agents:
            problems.append(f"重复的子智能体路由: {route.agent_id}")
        seen_agents.add(route.agent_id)
        if known_agents is not None and route.agent_id not in known_agents:
            problems.append(f"路由指向不存在的子智能体: {route.agent_id}")

    for rule in profile.intervention_rules:
        if rule.signal not in ALLOWED_SIGNALS:
            problems.append(f"未知信号 {rule.signal}")
        if rule.action not in ALLOWED_ACTIONS:
            problems.append(f"未知动作 {rule.action}")
        if rule.threshold < 1:
            problems.append(f"{rule.signal} 阈值必须 ≥1（0 会让干预立刻触发）")

    if not (MIN_BUDGET_MULTIPLIER <= profile.budget_multiplier <= MAX_BUDGET_MULTIPLIER):
        problems.append(f"预算倍数 {profile.budget_multiplier} 超出 [{MIN_BUDGET_MULTIPLIER}, {MAX_BUDGET_MULTIPLIER}]")
    if profile.max_react_turns != UNBOUNDED_REACT_TURNS and not (
        MIN_REACT_TURNS <= profile.max_react_turns <= MAX_REACT_TURNS
    ):
        problems.append(
            f"最大轮数 {profile.max_react_turns} 超出 [{MIN_REACT_TURNS}, {MAX_REACT_TURNS}]（{UNBOUNDED_REACT_TURNS} 表示不限）"
        )
    if not (MIN_MEMORY_BUDGET_MS <= profile.memory_budget_ms <= MAX_MEMORY_BUDGET_MS):
        problems.append(f"记忆检索预算 {profile.memory_budget_ms}ms 超出 [{MIN_MEMORY_BUDGET_MS}, {MAX_MEMORY_BUDGET_MS}]")
    if not (MIN_LOOP_ATTEMPTS <= profile.loop_max_attempts_per_requirement <= MAX_LOOP_ATTEMPTS):
        problems.append(
            f"单需求最大尝试次数 {profile.loop_max_attempts_per_requirement} 超出 [{MIN_LOOP_ATTEMPTS}, {MAX_LOOP_ATTEMPTS}]"
        )
    if profile.loop_strategy_change_after < 1:
        problems.append("换策略阈值必须 ≥1（0 会让每一轮都换策略）")

    return (not problems), problems
