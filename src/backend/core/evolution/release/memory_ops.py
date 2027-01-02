"""Memory reorganisation: the operation a finding proposes, and applying or undoing approved ones.

Low-risk confidence adjustments may apply automatically; deletion, cross-user sharing and anything
touching sensitive material require a human.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.evolution.constants import OP_MERGE, SCOPE_USER
from core.evolution.release.policy import ActivationError, lock_candidate
from core.foundation.db import engine as db_engine
from core.foundation.db.models import EvolutionMemoryOp
from core.foundation.infra.time import utc_now
from core.memory.constants import OP_REWEIGHT, OP_SUPERSEDE, STATUS_APPLIED, STATUS_REVERTED
from core.memory.recall.weights import invalidate

logger = logging.getLogger(__name__)

_MERGE_ACTION = OP_SUPERSEDE
_PROMOTION_WEIGHT = 0.6


# Operations safe to apply without review: a wrong reweight is recoverable, a wrong
# deletion or a cross-user leak is not.
_AUTO_APPLICABLE = frozenset({OP_REWEIGHT})


@dataclass
class MemoryOp:
    """One proposed change to memory content or retrieval policy."""

    operation: str
    memory_ref: str = ""
    scope: str = SCOPE_USER
    reason: str = ""
    before: Any = None
    after: Any = None
    sensitive: bool = False
    cross_user: bool = False

    @property
    def requires_human(self) -> bool:
        """Whether this op must be reviewed before it can take effect."""
        return self.operation not in _AUTO_APPLICABLE or self.sensitive or self.cross_user

    def to_dict(self) -> Dict[str, Any]:
        return {
            "operation": self.operation,
            "memory_ref": self.memory_ref,
            "scope": self.scope,
            "reason": self.reason,
            "before": self.before,
            "after": self.after,
            "requires_human": self.requires_human,
        }


def partition_by_approval(ops: Sequence[MemoryOp]) -> Tuple[List[MemoryOp], List[MemoryOp]]:
    """Split into (auto-applicable, needs-human)."""
    auto = [op for op in ops if not op.requires_human]
    manual = [op for op in ops if op.requires_human]
    return auto, manual


def _op_id(candidate_id: str, ref: str, operation: str) -> str:
    seed = f"{candidate_id}|{ref}|{operation}"
    return "mop_" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:20]


def _apply(
    db, ops: Sequence[MemoryOp], *, candidate_id: str, user_id: str, workspace_id: str = "default"
) -> Dict[str, List[Dict[str, Any]]]:
    """Record approved operations in the caller's transaction; reports applied vs refused."""

    applied: List[Dict[str, Any]] = []
    refused: List[Dict[str, Any]] = []

    for op in ops:
        operation = _MERGE_ACTION if op.operation == OP_MERGE else op.operation
        if operation not in (OP_REWEIGHT, OP_SUPERSEDE):
            refused.append(
                {
                    "memory_ref": op.memory_ref,
                    "operation": op.operation,
                    "reason": "no_executor_for_operation",
                }
            )
            continue
        if not op.memory_ref:
            refused.append({"memory_ref": "", "operation": operation, "reason": "missing_ref"})
            continue

        op_id = _op_id(candidate_id, op.memory_ref, operation)
        existing = db.get(EvolutionMemoryOp, op_id)
        if existing is not None and existing.status == STATUS_APPLIED:
            applied.append(
                {
                    "op_id": op_id,
                    "memory_ref": op.memory_ref,
                    "operation": operation,
                    "repeat": True,
                }
            )
            continue

        after = dict(op.after or {})
        before = dict(op.before or {})
        if operation == OP_REWEIGHT and "weight" not in after:
            refused.append(
                {
                    "memory_ref": op.memory_ref,
                    "operation": operation,
                    "reason": "reweight_without_target_weight",
                }
            )
            continue

        row = existing or EvolutionMemoryOp(op_id=op_id)
        row.candidate_id = candidate_id
        row.user_id = user_id
        row.workspace_id = workspace_id or "default"
        row.operation = operation
        row.memory_ref = op.memory_ref
        row.before_state = before or {"weight": 1.0}
        row.after_state = after or {"suppressed": True}
        row.reason = (op.reason or "")[:2000]
        row.status = STATUS_APPLIED
        row.applied_at = utc_now()
        row.reverted_at = None
        if existing is None:
            db.add(row)
        applied.append({"op_id": op_id, "memory_ref": op.memory_ref, "operation": operation})
    return {"applied": applied, "refused": refused}


def apply_memory_ops(
    ops: Sequence[MemoryOp],
    *,
    candidate_id: str,
    user_id: str,
    workspace_id: str = "default",
    approver: str = "",
) -> Dict[str, Any]:
    """Apply approved operations to the retrieval overlay and report applied vs refused."""

    with db_engine.SessionLocal() as db:
        outcome = _apply(
            db, ops, candidate_id=candidate_id, user_id=user_id, workspace_id=workspace_id
        )
        db.commit()

    invalidate(user_id, workspace_id)
    logger.info(
        "[memory-apply] candidate=%s user=%s applied=%d refused=%d approver=%s",
        candidate_id,
        user_id,
        len(outcome["applied"]),
        len(outcome["refused"]),
        approver,
    )
    return outcome


def revert(db, *, candidate_id: str = "", op_ids: Optional[Sequence[str]] = None) -> List[Any]:
    """Undo applied operations in the caller's transaction; returns their rows."""

    query = db.query(EvolutionMemoryOp).filter(EvolutionMemoryOp.status == STATUS_APPLIED)
    if candidate_id:
        query = query.filter(EvolutionMemoryOp.candidate_id == candidate_id)
    if op_ids:
        query = query.filter(EvolutionMemoryOp.op_id.in_(list(op_ids)))
    rows = query.all()
    now = utc_now()
    for row in rows:
        row.status, row.reverted_at = STATUS_REVERTED, now
    return rows


def reapply(db, op_ids: Sequence[str]) -> List[Any]:
    """Put reverted operations back in force in the caller's transaction; returns their rows."""

    rows = (
        db.query(EvolutionMemoryOp)
        .filter(
            EvolutionMemoryOp.op_id.in_(list(op_ids)), EvolutionMemoryOp.status == STATUS_REVERTED
        )
        .all()
    )
    for row in rows:
        row.status, row.reverted_at = STATUS_APPLIED, None
    return rows


def invalidate_overlays(rows: Sequence[Any]) -> None:
    """After the commit: drop the cached weights of everyone whose operations changed."""

    for user_id, workspace_id in {(row.user_id, row.workspace_id) for row in rows}:
        invalidate(user_id or "", workspace_id or "default")


def revert_memory_ops(
    *, candidate_id: str = "", op_ids: Optional[Sequence[str]] = None
) -> Dict[str, Any]:
    """Undo applied memory overlay operations by candidate_id or explicit op_ids."""

    if not candidate_id and not op_ids:
        return {"reverted": [], "reason": "nothing_specified"}
    with db_engine.SessionLocal() as db:
        rows = revert(db, candidate_id=candidate_id, op_ids=op_ids)
        reverted = [row.op_id for row in rows]
        db.commit()
        invalidate_overlays(rows)
    logger.info("[memory-apply] reverted %d ops (candidate=%s)", len(reverted), candidate_id)
    return {"reverted": reverted}


def demote_promoted_memories(
    *,
    candidate_id: str,
    user_id: str,
    memory_refs: Sequence[str],
    skill_id: str,
) -> Dict[str, Any]:
    """Down-weight memories compiled into a skill so rollback restores them."""
    refs = [str(ref) for ref in memory_refs if ref]
    if not refs:
        return {"applied": [], "refused": []}

    ops = [
        MemoryOp(
            operation=OP_REWEIGHT,
            memory_ref=ref,
            reason=f"已编译进技能 {skill_id}；知识有了更省的载体，但仍保留可回滚",
            before={"weight": 1.0},
            after={"weight": _PROMOTION_WEIGHT, "promoted_into": skill_id},
        )
        for ref in refs
    ]
    return apply_memory_ops(
        ops, candidate_id=candidate_id, user_id=user_id, approver="promotion_chain"
    )


def apply_memory_candidate(
    candidate_id: str, *, approver: str, require_user_id: str = ""
) -> Dict[str, Any]:
    """Apply an approved memory reorganisation candidate; it counts as live only if something changed."""

    with db_engine.SessionLocal() as db:
        candidate = lock_candidate(db, candidate_id)
        if approver == (candidate.proposer or ""):
            raise ActivationError("self_approval_forbidden", "生成者不能批准自己提出的候选")

        change = ((candidate.ir or {}).get("changes") or [{}])[0]
        user_id = str(change.get("user_id") or "") or require_user_id
        raw_ops = change.get("operations") or []
        if not user_id or not raw_ops:
            raise ActivationError("no_memory_payload", "候选未携带可执行的记忆操作")
        if require_user_id and user_id != require_user_id:
            raise ActivationError("not_your_memory", "该候选操作的是他人的记忆，不能由你批准")

        ops = [
            MemoryOp(
                operation=str(op.get("operation") or ""),
                memory_ref=str(op.get("memory_ref") or ""),
                scope=str(op.get("scope") or "user"),
                reason=str(op.get("reason") or ""),
                before=op.get("before"),
                after=op.get("after"),
            )
            for op in raw_ops
        ]
        outcome = _apply(db, ops, candidate_id=candidate_id, user_id=user_id)
        if not outcome["applied"]:
            reasons = "、".join(sorted({op["reason"] for op in outcome["refused"]}))
            raise ActivationError(
                "no_operation_applied", f"候选中的记忆操作都无法执行（{reasons}），记忆没有变化"
            )
        candidate.approved_by = approver
        candidate.approved_at = utc_now()
        candidate.status = "active"
        db.commit()

    invalidate(user_id, "default")
    logger.info(
        "[memory-apply] candidate=%s user=%s applied=%d refused=%d approver=%s",
        candidate_id,
        user_id,
        len(outcome["applied"]),
        len(outcome["refused"]),
        approver,
    )
    return {"candidate_id": candidate_id, "user_id": user_id, **outcome}
