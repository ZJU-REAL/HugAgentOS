"""L3 图谱演进 — 结构与可信度扫描及自动边界执行."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence

from core.evolution.constants import FUNCTIONAL_PREDICATES
from core.evolution.cycle.memory_scan import parse_time
from core.memory.graph.store import update_relation_state

logger = logging.getLogger(__name__)

_OP_REINFORCE = "reinforce_relation"
_OP_MERGE_ALIAS = "merge_alias"
_OP_REWEIGHT_RELATION = "reweight_relation"
_OP_SUPERSEDE_RELATION = "supersede_relation"
_OP_DEACTIVATE = "deactivate_relation"
_OP_FLAG_CONTRADICTION = "flag_contradiction"

_AUTO_OPS = frozenset({_OP_REINFORCE, _OP_REWEIGHT_RELATION})

_STALE_AFTER = timedelta(days=90)
_DECAY_FACTOR = 0.5
_WEIGHT_FLOOR = 0.2
_REINFORCE_STEP = 0.15
_WEIGHT_CEILING = 1.0


@dataclass
class GraphOp:
    """One proposed change to the graph, with its automation verdict."""

    operation: str
    relation_id: str = ""
    reason: str = ""
    payload: Dict[str, Any] = field(default_factory=dict)

    @property
    def auto(self) -> bool:
        return self.operation in _AUTO_OPS

    def to_dict(self) -> Dict[str, Any]:
        return {
            "operation": self.operation,
            "relation_id": self.relation_id,
            "reason": self.reason,
            "auto": self.auto,
            "payload": self.payload,
        }


def scan_graph_relations(
    relations: Sequence[Dict[str, Any]],
    *,
    observed_relation_ids: Optional[Dict[str, int]] = None,
    now: Optional[datetime] = None,
) -> List[GraphOp]:
    """Scan one scope's relations and propose automatic and manual graph operations."""
    now = now or datetime.now(timezone.utc)
    observed = observed_relation_ids or {}
    ops: List[GraphOp] = []
    by_functional_key: Dict[tuple, List[Dict[str, Any]]] = {}
    for relation in relations:
        predicate, source = _predicate(relation), str(relation.get("source") or "")
        if predicate in FUNCTIONAL_PREDICATES and source:
            by_functional_key.setdefault((source, predicate), []).append(relation)
        hits = int(observed.get(str(relation.get("relation_id") or ""), 0) or 0)
        ops += _relation_ops(relation, hits=hits, now=now)
    for (source, predicate), group in by_functional_key.items():
        if len({str(r.get("target") or "") for r in group} - {""}) > 1:
            ops.append(_conflict_op(source, predicate, group))
    return ops


def _predicate(relation: Dict[str, Any]) -> str:
    return str(relation.get("predicate") or "").lower()


def _relation_ops(relation: Dict[str, Any], *, hits: int, now: datetime) -> List[GraphOp]:
    """What one relation calls for on its own; ``hits`` is how many episodes used it this cycle."""
    relation_id = str(relation.get("relation_id") or "")
    weight = float(relation.get("weight") or 1.0)
    if hits > 0:
        return [
            GraphOp(
                operation=_OP_REINFORCE,
                relation_id=relation_id,
                reason=f"本周期被 {hits} 个 Episode 检索使用",
                payload={"weight": min(_WEIGHT_CEILING, weight + _REINFORCE_STEP * hits)},
            )
        ]
    ops: List[GraphOp] = []
    last_seen = parse_time(relation.get("last_seen_at"))
    if last_seen is not None and (now - last_seen) > _STALE_AFTER:
        if weight > _WEIGHT_FLOOR:
            ops.append(
                GraphOp(
                    operation=_OP_REWEIGHT_RELATION,
                    relation_id=relation_id,
                    reason=f"超过 {_STALE_AFTER.days} 天未再观察到，降权而非删除",
                    payload={"weight": max(_WEIGHT_FLOOR, weight * _DECAY_FACTOR)},
                )
            )
        else:
            ops.append(
                GraphOp(
                    operation=_OP_DEACTIVATE,
                    relation_id=relation_id,
                    reason="权重已到地板且长期未观察，建议人工确认后停用",
                    payload={"weight": weight},
                )
            )
    if _predicate(relation) == "alias_of" and relation_id:
        source, target = str(relation.get("source") or ""), str(relation.get("target") or "")
        ops.append(
            GraphOp(
                operation=_OP_MERGE_ALIAS,
                relation_id=relation_id,
                reason=f"存在别名边 {source} → {target}，建议人工确认后合并实体",
                payload={"source": source, "target": target},
            )
        )
    return ops


def _conflict_op(source: str, predicate: str, group: List[Dict[str, Any]]) -> GraphOp:
    """A subject may have one target per functional predicate: a replacement when the evidence
    shows which came later, a contradiction for a person to settle otherwise."""
    epoch_min = datetime.min.replace(tzinfo=timezone.utc)
    ordered = sorted(group, key=lambda r: parse_time(r.get("last_seen_at")) or epoch_min)
    newest, oldest = ordered[-1], ordered[0]
    newest_seen = parse_time(newest.get("last_seen_at"))
    oldest_seen = parse_time(oldest.get("last_seen_at"))
    replaced = (
        newest_seen is not None
        and oldest_seen is not None
        and newest_seen - oldest_seen > _STALE_AFTER
        and int(newest.get("seen_count") or 0) >= int(oldest.get("seen_count") or 0)
    )
    if replaced:
        return GraphOp(
            operation=_OP_SUPERSEDE_RELATION,
            relation_id=str(oldest.get("relation_id") or ""),
            reason=(
                f"「{source} {predicate}」的目标疑似由「{oldest.get('target')}」"
                f"更替为「{newest.get('target')}」"
            ),
            payload={
                "superseded_by": str(newest.get("relation_id") or ""),
                "old_target": str(oldest.get("target") or ""),
                "new_target": str(newest.get("target") or ""),
            },
        )
    targets = sorted({str(r.get("target") or "") for r in group} - {""})
    return GraphOp(
        operation=_OP_FLAG_CONTRADICTION,
        relation_id=str(newest.get("relation_id") or ""),
        reason=f"「{source} {predicate}」同时指向 {targets}，证据无法自行裁决",
        payload={
            "source": source,
            "predicate": predicate,
            "targets": targets,
            "relation_ids": [str(r.get("relation_id") or "") for r in group],
        },
    )


def apply_graph_ops(ops: Sequence[GraphOp], *, scope_user_id: str) -> Dict[str, Any]:
    """Apply automatic graph operations and return manual ones for review."""
    applied: List[Dict[str, Any]] = []
    manual: List[Dict[str, Any]] = []
    for op in ops:
        if not op.auto:
            manual.append(op.to_dict())
            continue
        try:
            ok = update_relation_state(
                op.relation_id, scope_user_id=scope_user_id, weight=op.payload.get("weight")
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("[graph-scan] auto op failed: %s", exc)
            ok = False
        applied.append({**op.to_dict(), "applied": bool(ok)})
    return {"applied": applied, "manual": manual}
