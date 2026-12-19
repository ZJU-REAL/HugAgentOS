"""Layered-evidence skill compiler data contract (V2)."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Sequence

PACK_SCHEMA_VERSION = "2"
MANIFEST_SCHEMA_VERSION = "2"

ROLE_APPLICABILITY = "applicability"
ROLE_DEPENDENCY = "dependency"
ROLE_CONSTRAINT = "constraint"
ROLE_EXCLUSION = "exclusion"
ROLE_ALIAS = "alias"
GRAPH_ROLES = frozenset({ROLE_APPLICABILITY, ROLE_DEPENDENCY, ROLE_CONSTRAINT, ROLE_EXCLUSION, ROLE_ALIAS})

_PREDICATE_ROLE = {
    "depends_on": ROLE_DEPENDENCY,
    "uses": ROLE_DEPENDENCY,
    "requires": ROLE_DEPENDENCY,
    "constrained_by": ROLE_CONSTRAINT,
    "alias_of": ROLE_ALIAS,
}
_FUNCTIONAL_PREDICATES = frozenset({"depends_on", "belongs_to", "responsible_for", "located_in"})
_SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9]{16,}"),
    re.compile(r"(?i)\b(api[_-]?key|token|secret|password|passwd)\s*[:=]\s*\S+"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._-]{16,}"),
    re.compile(r"[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s:@]+@"),
)


def role_for_predicate(predicate: str) -> str:
    return _PREDICATE_ROLE.get(str(predicate or "").strip().lower(), ROLE_APPLICABILITY)


@dataclass(frozen=True)
class EvidenceRef:
    """Auditable reference to one piece of evidence in any layer."""

    layer: str
    external_id: str = ""
    content_hash: str = ""
    tenant_id: str = "default"
    workspace_id: str = "default"
    user_id: str = ""
    confidentiality: str = "private"
    confidence: float = 0.0
    observed_at: str = ""

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["confidence"] = round(float(self.confidence), 4)
        return data

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "EvidenceRef":
        return cls(
            layer=str(raw.get("layer") or ""),
            external_id=str(raw.get("external_id") or ""),
            content_hash=str(raw.get("content_hash") or ""),
            tenant_id=str(raw.get("tenant_id") or "default"),
            workspace_id=str(raw.get("workspace_id") or "default"),
            user_id=str(raw.get("user_id") or ""),
            confidentiality=str(raw.get("confidentiality") or "private"),
            confidence=float(raw.get("confidence") or 0.0),
            observed_at=str(raw.get("observed_at") or ""),
        )


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


@dataclass
class CapabilityEvidencePackV2:
    """Content-addressed layered evidence pack for skill compilation."""

    candidate_scope: Dict[str, Any] = field(default_factory=dict)
    intent_cluster: Dict[str, Any] = field(default_factory=dict)
    profile_policy_refs: List[Dict[str, Any]] = field(default_factory=list)
    procedures: List[Dict[str, Any]] = field(default_factory=list)
    graph_context: List[Dict[str, Any]] = field(default_factory=list)
    episodes: List[Dict[str, Any]] = field(default_factory=list)
    successful_sequences: List[List[str]] = field(default_factory=list)
    ordering_constraints: List[Dict[str, Any]] = field(default_factory=list)
    failure_recoveries: List[Dict[str, Any]] = field(default_factory=list)
    negative_examples: List[Dict[str, Any]] = field(default_factory=list)
    required_tools: List[str] = field(default_factory=list)
    forbidden_tools: List[str] = field(default_factory=list)
    support: Dict[str, Any] = field(default_factory=dict)
    schema_version: str = PACK_SCHEMA_VERSION

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "CapabilityEvidencePackV2":
        dict_fields = ("candidate_scope", "intent_cluster", "support")
        list_fields = (
            "profile_policy_refs", "procedures", "graph_context", "episodes",
            "successful_sequences", "ordering_constraints", "failure_recoveries",
            "negative_examples", "required_tools", "forbidden_tools",
        )
        kwargs: Dict[str, Any] = {k: raw.get(k) or {} for k in dict_fields}
        kwargs.update({k: raw.get(k) or [] for k in list_fields})
        kwargs["schema_version"] = str(raw.get("schema_version") or PACK_SCHEMA_VERSION)
        return cls(**kwargs)

    def content_hash(self) -> str:
        """Deterministic SHA-256 content hash."""
        return "sha256:" + hashlib.sha256(_canonical(self.to_dict()).encode("utf-8")).hexdigest()

    @property
    def pack_id(self) -> str:
        return "pack_" + self.content_hash()[len("sha256:"):][:24]

    def validate(self) -> List[str]:
        """Validate layered-evidence invariants; returns violation codes."""
        violations: List[str] = []
        for relation in self.graph_context:
            role = str(relation.get("role") or "")
            if role not in GRAPH_ROLES:
                violations.append(f"graph_role_not_allowed:{role or 'missing'}")
            if not str(relation.get("relation_id") or ""):
                violations.append("graph_relation_missing_id")
        for ref in self.profile_policy_refs:
            if "content" in ref or "raw" in ref:
                violations.append("profile_raw_content_in_pack")
        if str((self.candidate_scope or {}).get("level") or "workspace") != "user":
            for proc in self.procedures:
                if str((proc.get("ref") or {}).get("confidentiality") or "") == "classified":
                    violations.append("classified_procedure_in_shared_pack")
        return violations

    def graph_conflicts(self) -> List[Dict[str, Any]]:
        """Detect conflicting targets for functional predicates on the same subject."""
        seen: Dict[tuple, str] = {}
        conflicts: List[Dict[str, Any]] = []
        for relation in self.graph_context:
            pred = str(relation.get("predicate") or "").lower()
            src, tgt = str(relation.get("source") or ""), str(relation.get("target") or "")
            if pred not in _FUNCTIONAL_PREDICATES or not src or not tgt:
                continue
            key = (src, pred)
            if (prev := seen.get(key)) is not None and prev != tgt:
                conflicts.append({"source": src, "predicate": pred, "targets": [prev, tgt]})
            else:
                seen[key] = tgt
        return conflicts


def build_manifest(pack: CapabilityEvidencePackV2, *, scope_level: str, risk_tier: str) -> Dict[str, Any]:
    """Deterministically derive the machine-readable skill manifest from ``pack``."""
    applies: List[Dict[str, Any]] = []
    excludes: List[Dict[str, Any]] = []
    dependencies: List[Dict[str, Any]] = []
    required_relations: List[str] = []

    for rel in pack.graph_context:
        role = str(rel.get("role") or "")
        entry = {k: str(rel.get(k) or "") for k in ("relation_id", "source", "predicate", "target")}
        if entry["relation_id"]:
            required_relations.append(entry["relation_id"])
        if role == ROLE_EXCLUSION:
            excludes.append(entry)
        elif role in (ROLE_DEPENDENCY, ROLE_CONSTRAINT):
            dependencies.append({**entry, "role": role})
        elif role == ROLE_APPLICABILITY:
            applies.append(entry)

    applies.extend({"task_type": str(t)} for t in (pack.intent_cluster.get("task_types") or []))
    excludes.extend({"task_type": str(t)} for t in (pack.intent_cluster.get("excluded_task_types") or []))
    conflicts = pack.graph_conflicts()
    return {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "scope": scope_level,
        "applies_when": applies,
        "excludes_when": excludes,
        "required_graph_relations": sorted(set(required_relations)),
        "required_tools": list(pack.required_tools),
        "forbidden_tools": list(pack.forbidden_tools),
        "dependencies": dependencies,
        "profile_policy_refs": list(pack.profile_policy_refs),
        "evidence_pack_id": pack.pack_id,
        "evidence_pack_hash": pack.content_hash(),
        "risk_tier": risk_tier,
        "graph_conflict": bool(conflicts),
        "graph_conflicts": conflicts,
    }


def _steps_section(body: str) -> str:
    match = re.search(r"^## 步骤\s*$(.*?)(?=^## |\Z)", body or "", re.MULTILINE | re.DOTALL)
    return match.group(1) if match else ""


def validate_candidate_structure(
    *,
    pack: CapabilityEvidencePackV2,
    manifest: Dict[str, Any],
    document_tools: Sequence[str],
    body: str,
    scope_level: str,
) -> List[str]:
    """Validate cross-layer boundaries on a compiled skill candidate."""
    violations = list(pack.validate())
    if widened := sorted(set(str(t) for t in document_tools) - set(pack.required_tools)):
        violations.append(f"tool_not_in_evidence:{widened}")

    if steps := _steps_section(body):
        compact_steps = steps.replace(" ", "")
        for rel in pack.graph_context:
            src, tgt, rel_name = str(rel.get("source") or ""), str(rel.get("target") or ""), str(rel.get("relationship") or "")
            if src and tgt and rel_name and f"{src}{rel_name}{tgt}" in compact_steps:
                violations.append(f"graph_relation_written_as_step:{rel.get('relation_id')}")

    if any(p.search(body or "") for p in _SECRET_PATTERNS):
        violations.append("secret_material_in_body")

    if scope_level != "user":
        for ref in manifest.get("profile_policy_refs") or []:
            if "content" in ref or "raw" in ref:
                violations.append("profile_raw_content_in_shared_skill")

    excluded_names = {
        str(e.get("task_type") or e.get("target") or e.get("source") or "")
        for e in (manifest.get("excludes_when") or [])
    } - {""}
    for proc in pack.procedures:
        if (applies_to := str(proc.get("applies_to") or "")) and applies_to in excluded_names:
            violations.append(f"l2_l3_contradiction:{applies_to}")

    if str(manifest.get("evidence_pack_hash") or "") != pack.content_hash():
        violations.append("evidence_pack_hash_mismatch")
    return violations
