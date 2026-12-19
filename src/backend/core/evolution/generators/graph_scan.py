"""L3 图谱演进 — 结构与可信度扫描及自动边界执行."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence

logger = logging.getLogger(__name__)

OP_REINFORCE = "reinforce_relation"
OP_MERGE_ALIAS = "merge_alias"
OP_REWEIGHT_RELATION = "reweight_relation"
OP_SUPERSEDE_RELATION = "supersede_relation"
OP_DEACTIVATE = "deactivate_relation"
OP_FLAG_CONTRADICTION = "flag_contradiction"
OP_SUGGEST_MISSING = "suggest_missing_relation"

AUTO_OPS = frozenset({OP_REINFORCE, OP_REWEIGHT_RELATION})
FUNCTIONAL_PREDICATES = frozenset({"depends_on", "belongs_to", "responsible_for", "located_in"})

STALE_DAYS = 90
DECAY_FACTOR = 0.5
WEIGHT_FLOOR = 0.2
REINFORCE_STEP = 0.15
WEIGHT_CEILING = 1.0
MISSING_MENTION_THRESHOLD = 3


@dataclass
class GraphOp:
    """One proposed change to the graph, with its automation verdict."""

    operation: str
    relation_id: str = ""
    reason: str = ""
    payload: Dict[str, Any] = field(default_factory=dict)

    @property
    def auto(self) -> bool:
        return self.operation in AUTO_OPS

    def to_dict(self) -> Dict[str, Any]:
        return {
            "operation": self.operation,
            "relation_id": self.relation_id,
            "reason": self.reason,
            "auto": self.auto,
            "payload": self.payload,
        }


def _parse_when(raw: Any) -> Optional[datetime]:
    if isinstance(raw, datetime):
        return raw if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def scan_graph_relations(
    relations: Sequence[Dict[str, Any]],
    *,
    observed_relation_ids: Optional[Dict[str, int]] = None,
    entity_mentions: Optional[Dict[str, int]] = None,
    now: Optional[datetime] = None,
) -> List[GraphOp]:
    """Scan one scope's relations and propose automatic and manual graph operations."""
    now = now or datetime.now(timezone.utc)
    observed = observed_relation_ids or {}
    stale_delta = timedelta(days=STALE_DAYS)
    ops: List[GraphOp] = []
    by_functional_key: Dict[tuple, List[Dict[str, Any]]] = {}
    known_entities: set = set()

    for relation in relations:
        relation_id = str(relation.get("relation_id") or "")
        predicate = str(relation.get("predicate") or "").lower()
        source = str(relation.get("source") or "")
        target = str(relation.get("target") or "")
        weight = float(relation.get("weight") or 1.0)
        known_entities.update({source, target} - {""})

        if predicate in FUNCTIONAL_PREDICATES and source:
            by_functional_key.setdefault((source, predicate), []).append(relation)

        hits = int(observed.get(relation_id, 0) or 0)
        if hits > 0:
            ops.append(GraphOp(
                operation=OP_REINFORCE,
                relation_id=relation_id,
                reason=f"本周期被 {hits} 个 Episode 检索使用",
                payload={"weight": min(WEIGHT_CEILING, weight + REINFORCE_STEP * hits)},
            ))
            continue

        last_seen = _parse_when(relation.get("last_seen_at"))
        if last_seen is not None and (now - last_seen) > stale_delta:
            if weight > WEIGHT_FLOOR:
                ops.append(GraphOp(
                    operation=OP_REWEIGHT_RELATION,
                    relation_id=relation_id,
                    reason=f"超过 {STALE_DAYS} 天未再观察到，降权而非删除",
                    payload={"weight": max(WEIGHT_FLOOR, weight * DECAY_FACTOR)},
                ))
            else:
                ops.append(GraphOp(
                    operation=OP_DEACTIVATE,
                    relation_id=relation_id,
                    reason="权重已到地板且长期未观察，建议人工确认后停用",
                    payload={"weight": weight},
                ))

        if predicate == "alias_of" and relation_id:
            ops.append(GraphOp(
                operation=OP_MERGE_ALIAS,
                relation_id=relation_id,
                reason=f"存在别名边 {source} → {target}，建议人工确认后合并实体",
                payload={"source": source, "target": target},
            ))

    epoch_min = datetime.min.replace(tzinfo=timezone.utc)
    for (source, predicate), group in by_functional_key.items():
        targets = {str(r.get("target") or "") for r in group} - {""}
        if len(targets) < 2:
            continue
        ordered = sorted(group, key=lambda r: _parse_when(r.get("last_seen_at")) or epoch_min)
        newest, oldest = ordered[-1], ordered[0]
        newest_seen, oldest_seen = _parse_when(newest.get("last_seen_at")), _parse_when(oldest.get("last_seen_at"))
        stale_gap = newest_seen is not None and oldest_seen is not None and (newest_seen - oldest_seen) > stale_delta
        if stale_gap and int(newest.get("seen_count") or 0) >= int(oldest.get("seen_count") or 0):
            ops.append(GraphOp(
                operation=OP_SUPERSEDE_RELATION,
                relation_id=str(oldest.get("relation_id") or ""),
                reason=f"「{source} {predicate}」的目标疑似由「{oldest.get('target')}」更替为「{newest.get('target')}」",
                payload={
                    "superseded_by": str(newest.get("relation_id") or ""),
                    "old_target": str(oldest.get("target") or ""),
                    "new_target": str(newest.get("target") or ""),
                },
            ))
        else:
            sorted_targets = sorted(targets)
            ops.append(GraphOp(
                operation=OP_FLAG_CONTRADICTION,
                relation_id=str(newest.get("relation_id") or ""),
                reason=f"「{source} {predicate}」同时指向 {sorted_targets}，证据无法自行裁决",
                payload={
                    "source": source,
                    "predicate": predicate,
                    "targets": sorted_targets,
                    "relation_ids": [str(r.get("relation_id") or "") for r in group],
                },
            ))

    for entity, mentions in (entity_mentions or {}).items():
        if int(mentions) >= MISSING_MENTION_THRESHOLD and entity not in known_entities:
            ops.append(GraphOp(
                operation=OP_SUGGEST_MISSING,
                reason=f"实体「{entity}」在 {mentions} 个 Episode 中被依赖，图谱中没有对应边",
                payload={"entity": entity, "mentions": int(mentions)},
            ))
    return ops


def apply_graph_ops(ops: Sequence[GraphOp], *, scope_user_id: str) -> Dict[str, Any]:
    """Apply automatic graph operations and return manual ones for review."""
    applied: List[Dict[str, Any]] = []
    manual: List[Dict[str, Any]] = []
    for op in ops:
        if not op.auto:
            manual.append(op.to_dict())
            continue
        try:
            from core.memory.graph import update_relation_state

            ok = update_relation_state(op.relation_id, scope_user_id=scope_user_id, weight=op.payload.get("weight"))
        except Exception as exc:  # noqa: BLE001
            logger.debug("[graph-scan] auto op failed: %s", exc)
            ok = False
        applied.append({**op.to_dict(), "applied": bool(ok)})
    return {"applied": applied, "manual": manual}
