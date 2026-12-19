"""Idempotent, reversible application of approved memory reorganisation operations."""
from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence

from core.evolution.constants import OP_MERGE
from core.evolution.generators.memory_ops import MemoryOp
from core.memory.constants import OP_REWEIGHT, OP_SUPERSEDE, STATUS_APPLIED, STATUS_REVERTED

logger = logging.getLogger(__name__)

MERGE_ACTION = OP_SUPERSEDE
PROMOTION_WEIGHT = 0.6


def _op_id(candidate_id: str, ref: str, operation: str) -> str:
    seed = f"{candidate_id}|{ref}|{operation}"
    return "mop_" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:20]


def apply_memory_ops(
    ops: Sequence[MemoryOp],
    *,
    candidate_id: str,
    user_id: str,
    workspace_id: str = "default",
    approver: str = "",
) -> Dict[str, Any]:
    """Apply approved operations to the retrieval overlay and report applied vs refused."""
    from core.db.engine import SessionLocal
    from core.db.models import EvolutionMemoryOp
    from core.memory.weights import invalidate

    applied: List[Dict[str, Any]] = []
    refused: List[Dict[str, Any]] = []

    with SessionLocal() as db:
        for op in ops:
            operation = MERGE_ACTION if op.operation == OP_MERGE else op.operation
            if operation not in (OP_REWEIGHT, OP_SUPERSEDE):
                refused.append({"memory_ref": op.memory_ref, "operation": op.operation, "reason": "no_executor_for_operation"})
                continue
            if not op.memory_ref:
                refused.append({"memory_ref": "", "operation": operation, "reason": "missing_ref"})
                continue

            op_id = _op_id(candidate_id, op.memory_ref, operation)
            existing = db.get(EvolutionMemoryOp, op_id)
            if existing is not None and existing.status == STATUS_APPLIED:
                applied.append({"op_id": op_id, "memory_ref": op.memory_ref, "operation": operation, "repeat": True})
                continue

            after = dict(op.after or {})
            before = dict(op.before or {})
            if operation == OP_REWEIGHT and "weight" not in after:
                refused.append({"memory_ref": op.memory_ref, "operation": operation, "reason": "reweight_without_target_weight"})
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
            row.applied_at = datetime.now(timezone.utc)
            row.reverted_at = None
            if existing is None:
                db.add(row)
            applied.append({"op_id": op_id, "memory_ref": op.memory_ref, "operation": operation})
        db.commit()

    invalidate(user_id, workspace_id)
    logger.info(
        "[memory-apply] candidate=%s user=%s applied=%d refused=%d approver=%s",
        candidate_id, user_id, len(applied), len(refused), approver,
    )
    return {"applied": applied, "refused": refused}


def revert_memory_ops(
    *, candidate_id: str = "", op_ids: Optional[Sequence[str]] = None
) -> Dict[str, Any]:
    """Undo applied memory overlay operations by candidate_id or explicit op_ids."""
    from core.db.engine import SessionLocal
    from core.db.models import EvolutionMemoryOp
    from core.memory.weights import invalidate

    if not candidate_id and not op_ids:
        return {"reverted": [], "reason": "nothing_specified"}

    reverted: List[str] = []
    touched: List[tuple] = []
    with SessionLocal() as db:
        query = db.query(EvolutionMemoryOp).filter(EvolutionMemoryOp.status == STATUS_APPLIED)
        if candidate_id:
            query = query.filter(EvolutionMemoryOp.candidate_id == candidate_id)
        if op_ids:
            query = query.filter(EvolutionMemoryOp.op_id.in_(list(op_ids)))
        now = datetime.now(timezone.utc)
        for row in query.all():
            row.status = STATUS_REVERTED
            row.reverted_at = now
            reverted.append(row.op_id)
            touched.append((row.user_id, row.workspace_id))
        db.commit()

    for user_id, workspace_id in set(touched):
        invalidate(user_id or "", workspace_id or "default")
    logger.info("[memory-apply] reverted %d ops (candidate=%s)", len(reverted), candidate_id)
    return {"reverted": reverted}


def demote_promoted_memories(
    *,
    candidate_id: str,
    user_id: str,
    memory_refs: Sequence[str],
    skill_id: str,
    workspace_id: str = "default",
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
            after={"weight": PROMOTION_WEIGHT, "promoted_into": skill_id},
        )
        for ref in refs
    ]
    return apply_memory_ops(
        ops, candidate_id=candidate_id, user_id=user_id, workspace_id=workspace_id, approver="promotion_chain"
    )


def apply_memory_candidate(
    candidate_id: str, *, approver: str, require_user_id: str = ""
) -> Dict[str, Any]:
    """Apply an approved memory reorganisation candidate."""
    from core.db.engine import SessionLocal
    from core.db.models.evolution import EvolutionCandidate
    from core.evolution.cycle.activation_types import ActivationError

    with SessionLocal() as db:
        candidate = db.get(EvolutionCandidate, candidate_id)
        if candidate is None:
            raise ActivationError("candidate_not_found", f"候选不存在: {candidate_id}")
        if approver == (candidate.proposer or ""):
            raise ActivationError("self_approval_forbidden", "生成者不能批准自己提出的候选")

        change = ((candidate.ir or {}).get("changes") or [{}])[0]
        user_id = str(change.get("user_id") or "") or require_user_id
        raw_ops = change.get("operations") or []
        if not user_id or not raw_ops:
            raise ActivationError("no_memory_payload", "候选未携带可执行的记忆操作")
        if require_user_id and user_id != require_user_id:
            raise ActivationError("not_your_memory", "该候选操作的是他人的记忆，不能由你批准")

        candidate.approved_by = approver
        candidate.approved_at = datetime.now(timezone.utc)
        candidate.status = "active"
        db.commit()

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
    outcome = apply_memory_ops(ops, candidate_id=candidate_id, user_id=user_id, approver=approver)
    return {"candidate_id": candidate_id, "user_id": user_id, **outcome}
