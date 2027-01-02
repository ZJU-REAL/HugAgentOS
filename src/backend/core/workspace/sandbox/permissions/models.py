"""Vocabulary of the local command classifier: decisions, danger categories, grants, policy."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Sequence, Set
from core.workspace.sandbox.constants import ALLOW, CONFIRM, DANGER_REASON_PREFIX, DEFAULT_DANGER


def danger_categories(reasons: Sequence[str]) -> Set[str]:
    """Danger categories behind a verdict, recovered from its reasons."""
    return {
        reason[len(DANGER_REASON_PREFIX) :]
        for reason in reasons
        if reason.startswith(DANGER_REASON_PREFIX)
    }


@dataclass(frozen=True)
class Grant:
    """A user-authorized local directory; ``mode`` is ``"read"`` or ``"readwrite"``."""

    path: str
    mode: str = "readwrite"


@dataclass(frozen=True)
class Policy:
    """User-configurable local-execution policy; dispositions are block / confirm / allow.

    ``out_of_scope`` applies to paths outside the workspace root and every grant.
    ``workspace_write`` is the disposition of **every** write (stored presets fixed the
    name): ``block`` also covers read-write grants. ``danger`` overrides DEFAULT_DANGER per
    category.
    """

    out_of_scope: str = "confirm"
    workspace_write: str = "allow"
    danger: dict = field(default_factory=dict)

    def disposition_for(self, category: str) -> str:
        return self.danger.get(category, DEFAULT_DANGER.get(category, CONFIRM))


@dataclass
class EvalResult:
    """Outcome of :func:`evaluate_local_command`; ``reasons`` go to the audit log."""

    decision: str
    reasons: List[str] = field(default_factory=list)
    # Canonical host paths the command is expected to modify: the one-shot OS-sandbox writable
    # set once the command is allowed. Read operands (the source of ``cp``) must never appear.
    write_paths: List[str] = field(default_factory=list)

    def __bool__(self) -> bool:  # allow `if result:` truthiness on allow
        return self.decision == ALLOW
