"""把分散在四个存储里的证据解析成一个不可变 pack（``evidence/pack``）。

* Episode 证据直接来自 episode views；
* L2 procedures 由 loop 侧解析，这里补上 :class:`EvidenceRef`；
* L3 relations 来自 Episode 记录的检索事件，实体文本从 ref-shadow 的 preview 兜底解析，
  Neo4j 不可用时证据仍可反查；
* L1 只投影成策略引用；共享技能里出现 L1 原文即违规，由 ``pack.validate()`` 拒绝。

隔离在这里执行：pack 只收 scope 覆盖的证据。产出内容寻址，同一批证据永远解析出
同一个 ``pack_id``。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Set

from core.evolution.evidence.pack import EvidencePack, EvidenceRef, role_for_predicate
from core.memory.constants import LAYER_GRAPH
from core.memory.recall.ref_shadow import resolve_ref

# 一个 pack 携带的每层证据上限。够重建决策，又不至于让 pack 自己变成隐私面。
_MAX_EPISODES = 20
_MAX_RELATIONS = 20
_MAX_PROCEDURES = 12
_MAX_FAILURES = 8

_LAYER_PROCEDURE = "procedure"  # L2 in the pack's vocabulary, beside ``LAYER_GRAPH``


def _relation_display(content_hash: str, *, user_id: str, workspace_id: str) -> Dict[str, str]:
    """(source, relationship, target) for one traced relation.

    The trace event carries refs, not entity text. The shadow row's preview is
    exactly ``"A → 关系 → B"``, which recovers the text without touching Neo4j;
    a miss degrades to empty strings.
    """
    keys = ("source", "relationship", "target")
    if content_hash:
        row = resolve_ref(
            user_id=user_id, content_hash=content_hash, layer=LAYER_GRAPH, workspace_id=workspace_id
        )
        parts = [p.strip() for p in str(getattr(row, "content_preview", "") or "").split("→")]
        if len(parts) == 3 and all(parts):
            return dict(zip(keys, parts))
    return dict.fromkeys(keys, "")


def _episode_entry(view: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "episode_id": str(view.get("episode_id") or ""),
        "chat_id": str(view.get("chat_id") or ""),
        "user_id": str(view.get("user_id") or ""),
        "verdict": str(view.get("verdict") or "unknown"),
        "task_type": str(view.get("task_type") or "chat"),
        "tool_sequence": [str(t) for t in (view.get("tool_sequence") or [])][:16],
        "objective": str(view.get("objective") or "")[:160],
        # Replay 覆盖判断需要区分「带 L3 依赖」与「不带依赖」两类场景。
        "used_graph": bool(view.get("graph_relations") or view.get("graph_refs")),
    }


@dataclass
class _Runs:
    """What the supporting episodes show, in the order they were given."""

    episodes: List[Dict[str, Any]] = field(default_factory=list)
    failures: List[Dict[str, Any]] = field(default_factory=list)
    negatives: List[Dict[str, Any]] = field(default_factory=list)
    sequences: List[List[str]] = field(default_factory=list)
    tools: List[str] = field(default_factory=list)
    users: Set[str] = field(default_factory=set)
    workspaces: Set[str] = field(default_factory=set)
    chats: Set[str] = field(default_factory=set)
    signatures: Set[str] = field(default_factory=set)

    def add(self, view: Dict[str, Any]) -> None:
        entry = _episode_entry(view)
        sequence = entry["tool_sequence"]
        self.episodes.append(entry)
        self.users.add(entry["user_id"])
        self.chats.add(entry["chat_id"] or entry["episode_id"])
        self.workspaces.add(str(view.get("workspace_id") or "default"))
        if sequence:
            self.signatures.add("→".join(sequence))
        if entry["verdict"] == "success":
            if sequence and sequence not in self.sequences:
                self.sequences.append(sequence)
            self.tools.extend(t for t in dict.fromkeys(sequence) if t not in self.tools)
        elif entry["verdict"] == "failed":
            self.failures.append(
                {
                    "episode_id": entry["episode_id"],
                    "objective": entry["objective"],
                    "tool_sequence": sequence[:12],
                    "failed_at": str(view.get("failed_tool") or ""),
                    "error": str(view.get("error") or "")[:200],
                }
            )
            self.negatives.append(entry)

    def support(self) -> Dict[str, Any]:
        succeeded = sum(1 for entry in self.episodes if entry["verdict"] == "success")
        return {
            "occasions": len(self.chats - {""}) or len(self.episodes),
            "success_rate": round(succeeded / len(self.episodes), 4) if self.episodes else 0.0,
            "plan_variety": len(self.signatures),
            "workspace_count": len(self.workspaces - {""}) or 1,
            "user_count": len(self.users - {""}),
        }


def _graph_context(views: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """L3：Episode 检索到过的图谱关系，带稳定 relation_id。"""
    context: Dict[str, Dict[str, Any]] = {}
    for view in views:
        user_id = str(view.get("user_id") or "")
        for relation in view.get("graph_relations") or []:
            relation_id = str(relation.get("relation_id") or "")
            content_hash = str(relation.get("content_hash") or "")
            key = relation_id or content_hash
            if not key or key in context:
                continue
            predicate = str(relation.get("predicate") or "")
            workspace_id = str(relation.get("workspace_id") or "default")
            context[key] = {
                "relation_id": relation_id,
                "content_hash": content_hash,
                "predicate": predicate,
                "role": role_for_predicate(predicate),
                "confidence": float(relation.get("confidence") or 0.0),
                "workspace_id": workspace_id,
                **_relation_display(content_hash, user_id=user_id, workspace_id=workspace_id),
            }
            if len(context) >= _MAX_RELATIONS:
                return list(context.values())
    return list(context.values())


def _typed_procedure(procedure: Dict[str, Any], tenant_id: str) -> Dict[str, Any]:
    """L2：引用进血缘，内容进文档。"""
    ref = EvidenceRef(
        layer=_LAYER_PROCEDURE,
        external_id=str(procedure.get("ref") or ""),
        content_hash=str(procedure.get("content_hash") or ""),
        tenant_id=tenant_id,
        workspace_id=str(procedure.get("workspace_id") or "default"),
        user_id=str(procedure.get("user_id") or ""),
        confidentiality=str(procedure.get("confidentiality") or "private"),
    )
    return {
        "ref": ref.to_dict(),
        "rule": str(procedure.get("rule") or ""),
        "why": str(procedure.get("why") or ""),
        "applies_to": str(procedure.get("applies_to") or ""),
        "user_id": ref.user_id,
    }


# L1：只投影策略引用。个性化在运行时绑定，绝不进共享技能正文。
_PROFILE_POLICY = {
    "policy": "bind_user_profile_at_runtime",
    "reason": "输出语言/语气等个性化由 L1 在运行时绑定，不写入技能",
}


def resolve_capability_pack(
    *,
    views: Sequence[Dict[str, Any]],
    intent_cluster: Optional[Dict[str, Any]] = None,
    procedures: Sequence[Dict[str, Any]] = (),
    ordering_constraints: Sequence[Dict[str, Any]] = (),
    scope: Optional[Dict[str, str]] = None,
    tenant_id: str = "default",
) -> EvidencePack:
    """Resolve one candidate's evidence into an immutable, content-addressed pack.

    ``views`` are the supporting episode views (already restricted to the
    cluster / pattern). Tenant isolation is enforced here: an episode from a
    different tenant is dropped, never silently included — a workspace skill
    must not be compiled from another tenant's behaviour.
    """
    scope = dict(scope or {})
    scope_level = str(scope.pop("level", "") or "workspace")
    tenant_id = tenant_id or "default"

    runs = _Runs()
    for view in views:
        if str(view.get("tenant_id") or "default") == tenant_id:
            runs.add(view)

    return EvidencePack(
        candidate_scope={"level": scope_level, "tenant_id": tenant_id, **scope},
        intent_cluster={
            "representative": str((intent_cluster or {}).get("representative") or "")[:160],
            "task_types": sorted({entry["task_type"] for entry in runs.episodes}),
            "excluded_task_types": [
                str(t) for rule in ordering_constraints for t in (rule.get("contradicted_in") or [])
            ],
        },
        profile_policy_refs=[dict(_PROFILE_POLICY)] if runs.users - {""} else [],
        procedures=[_typed_procedure(p, tenant_id) for p in list(procedures)[:_MAX_PROCEDURES]],
        graph_context=_graph_context(views),
        episodes=runs.episodes[:_MAX_EPISODES],
        successful_sequences=runs.sequences[:6],
        ordering_constraints=[dict(rule) for rule in ordering_constraints],
        failure_recoveries=runs.failures[:_MAX_FAILURES],
        negative_examples=runs.negatives[:_MAX_FAILURES],
        required_tools=runs.tools,
        support=runs.support(),
    )
