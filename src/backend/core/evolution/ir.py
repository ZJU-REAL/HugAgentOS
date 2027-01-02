"""Evolution IR — shared change envelope and security invariant validation."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.evolution.constants import RISK_HIGH, RISK_LOW, RISK_MEDIUM

SCHEMA_VERSION = "1.0"

OP_WHITELIST: Dict[str, Tuple[str, ...]] = {
    "memory": ("write", "update", "merge", "delete", "reweight", "read_policy"),
    "skill": ("new", "patch", "merge", "deprecate", "test"),
    "agent_profile": ("new", "patch", "activate", "deprecate"),
    "subagent": ("new", "patch", "deprecate"),
    "workflow": ("route", "dag", "budget", "reviewer", "rollback"),
    "ontology": ("term", "relation", "constraint", "workflow", "false_positive"),
    "prompt": ("patch", "new", "activate"),
}
CAPABILITY_KINDS = ("agent_profile", "subagent")
RISK_TIERS = (RISK_LOW, RISK_MEDIUM, RISK_HIGH)
MIN_VERIFICATION = {
    RISK_LOW: ("replay",),
    RISK_MEDIUM: ("replay", "shadow"),
    RISK_HIGH: ("replay", "shadow", "canary", "human_approval"),
}


def _tools_in_changes(changes: Sequence[Dict[str, Any]]) -> List[str]:
    return [
        str(item)
        for change in (changes or [])
        for key in ("tool_allowlist", "tools_allowlist", "requested_tools")
        if isinstance(value := change.get(key), (list, tuple))
        for item in value
    ]


class InvariantViolation(Exception):
    """A candidate that must never reach a reviewer."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class Rollback:
    version_id: str = ""
    triggers: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {"version_id": self.version_id, "triggers": list(self.triggers)}


def _rule_content(rule: Dict[str, Any]) -> Dict[str, Any]:
    """What an ordering rule says, without how often it was seen."""
    evidence = {"support", "contexts"}
    if not rule.get("contradicted_in"):
        evidence.add("validated_in")  # only decides where a contradicted rule still applies
    return {key: value for key, value in rule.items() if key not in evidence}


def stable_changes(changes: Any) -> List[Any]:
    """``changes`` without the parts that move while the proposal stays the same."""

    def stable(change: Any) -> Any:
        if not isinstance(change, dict):
            return change
        kept = {key: value for key, value in change.items() if key != "manifest"}
        rules = kept.get("ordering_constraints")
        if isinstance(rules, list):
            # The rules arrive sorted by how often they were seen.
            kept["ordering_constraints"] = sorted(
                (_rule_content(rule) for rule in rules),
                key=lambda rule: json.dumps(rule, sort_keys=True, ensure_ascii=False),
            )
        return kept

    return [stable(change) for change in changes or []]


@dataclass
class EvolutionIR:
    """The change envelope shared by every asset kind."""

    target_kind: str
    target_asset_id: str
    base_version: str
    operation: str
    hypothesis: str = ""
    changes: List[Dict[str, Any]] = field(default_factory=list)
    evidence_refs: List[str] = field(default_factory=list)
    constraints: List[str] = field(default_factory=list)
    evaluation_plan: Dict[str, Any] = field(default_factory=dict)
    rollback: Rollback = field(default_factory=Rollback)
    risk_tier: str = RISK_MEDIUM
    scope: Dict[str, str] = field(default_factory=dict)
    requested_tools: List[str] = field(default_factory=list)
    schema_version: str = SCHEMA_VERSION
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "target": {"kind": self.target_kind, "asset_id": self.target_asset_id, "base_version": self.base_version},
            "operation": self.operation,
            "hypothesis": self.hypothesis,
            "changes": self.changes,
            "evidence_refs": list(self.evidence_refs),
            "constraints": list(self.constraints),
            "evaluation_plan": self.evaluation_plan,
            "rollback": self.rollback.to_dict(),
            "risk_tier": self.risk_tier,
            "scope": self.scope,
            "requested_tools": list(self.requested_tools),
            "created_at": self.created_at,
        }

    def change_checksum(self) -> str:
        """Content hash of the change for candidate de-duplication."""
        payload = json.dumps(
            {
                "kind": self.target_kind,
                "asset": self.target_asset_id,
                "base": self.base_version,
                "op": self.operation,
                "changes": stable_changes(self.changes),
            },
            sort_keys=True, ensure_ascii=False,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def validate_ir(
    ir: EvolutionIR,
    *,
    base_tools: Optional[Sequence[str]] = None,
    allowed_scopes: Optional[Sequence[str]] = None,
    credit_decision: Optional[Dict[str, Any]] = None,
    known_concepts: Optional[Sequence[str]] = None,
) -> None:
    """Enforce security invariants before a candidate reaches a human reviewer."""
    if ir.target_kind == "ontology" and ir.operation == "activate":
        raise InvariantViolation("ontology_self_activation", "本体候选永不允许自动激活")
    if ir.target_kind not in OP_WHITELIST:
        raise InvariantViolation("unknown_kind", f"未知资产类型 {ir.target_kind}")
    if ir.operation not in OP_WHITELIST[ir.target_kind]:
        raise InvariantViolation("operation_not_allowed", f"{ir.target_kind} 不允许操作 {ir.operation}")
    if not ir.target_asset_id:
        raise InvariantViolation("missing_target", "候选必须指明目标资产")
    if ir.risk_tier not in RISK_TIERS:
        raise InvariantViolation("bad_risk_tier", f"未知风险等级 {ir.risk_tier}")
    if credit_decision is None:
        raise InvariantViolation("missing_credit", "候选必须引用一个归因决策")
    if not credit_decision.get("may_produce_candidate", False):
        raise InvariantViolation("credit_forbids_candidate", "该归因决策不允许产出资产候选（低置信 / 不可识别 / 非资产原因）")

    if base_tools is not None:
        base_set = set(base_tools)
        widened = set(ir.requested_tools) - base_set
        if ir.target_kind in CAPABILITY_KINDS:
            widened |= set(_tools_in_changes(ir.changes)) - base_set
        if widened:
            raise InvariantViolation("tool_escalation", f"候选试图扩大工具授权: {sorted(widened)}")

    if ir.target_kind == "subagent" and any(c.get("may_delegate") for c in ir.changes):
        raise InvariantViolation("subagent_nesting", "子智能体不得再派生子智能体（限一层）")

    if allowed_scopes is not None and ir.scope:
        scope_value = ir.scope.get("level") or ""
        if scope_value and scope_value not in allowed_scopes:
            raise InvariantViolation("scope_escalation", f"候选作用域 {scope_value} 超出允许范围 {list(allowed_scopes)}")

    if ir.operation != "test" and not ir.rollback.version_id:
        raise InvariantViolation("missing_rollback", "候选必须声明回滚目标版本")

    if known_concepts is not None and ir.target_kind == "ontology":
        for change in ir.changes:
            if (ref := str(change.get("concept") or "")) and ref not in known_concepts:
                raise InvariantViolation("dangling_concept", f"候选引用了不存在的概念 {ref}")


def required_verification(risk_tier: str) -> Tuple[str, ...]:
    return MIN_VERIFICATION.get(risk_tier, MIN_VERIFICATION[RISK_HIGH])


def new_candidate_id() -> str:
    return f"cand_{uuid.uuid4().hex[:20]}"
