"""Memory evolution operations (GCE ticket 21).

Memory should not only accumulate: findings propose reweights and merges as
``MemoryOp`` values. Automation ceiling: low-risk confidence adjustments may
apply automatically. Deletion, cross-user sharing and anything touching
sensitive material require a human.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Sequence, Tuple
from core.evolution.constants import SCOPE_USER
from core.memory.constants import OP_REWEIGHT

logger = logging.getLogger(__name__)

# Operations safe to apply without review. Everything else escalates — the
# asymmetry is deliberate: a wrong reweight is recoverable, a wrong deletion or
# a cross-user leak is not.
AUTO_APPLICABLE = frozenset({OP_REWEIGHT})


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
        if self.operation not in AUTO_APPLICABLE:
            return True
        return bool(self.sensitive or self.cross_user)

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
