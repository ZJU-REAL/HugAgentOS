"""Vocabulary of the local command classifier: decisions, danger categories, grants, policy."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Sequence, Set
from core.sandbox.constants import ALLOW, CONFIRM, DANGER_REASON_PREFIX, DEFAULT_DANGER


def danger_categories(reasons: Sequence[str]) -> Set[str]:
    """Danger categories behind a verdict, recovered from its reasons."""
    return {
        reason[len(DANGER_REASON_PREFIX) :]
        for reason in reasons
        if reason.startswith(DANGER_REASON_PREFIX)
    }


@dataclass(frozen=True)
class Grant:
    """A user-authorized local directory.

    ``mode`` is ``"read"`` or ``"readwrite"``. A read-only grant lets the agent
    read inside the directory but a write-intent command targeting it is treated
    as out-of-scope.
    """

    path: str
    mode: str = "readwrite"


@dataclass(frozen=True)
class Policy:
    """User-configurable local-execution policy.

    ``out_of_scope``: disposition when a command targets a path outside the
    workspace root and outside every grant. One of ``block`` / ``confirm`` /
    ``allow``.

    ``workspace_write``: global write disposition (named for backward-compatible
    preset storage). ``strict`` sets it to ``block`` so neither the workspace nor
    an otherwise read-write Grant can be modified.

    ``danger``: per-category disposition. Missing categories fall back to the
    built-in defaults below.
    """

    out_of_scope: str = "confirm"
    workspace_write: str = "allow"
    danger: dict = field(default_factory=dict)

    def disposition_for(self, category: str) -> str:
        return self.danger.get(category, DEFAULT_DANGER.get(category, CONFIRM))


@dataclass
class EvalResult:
    """Outcome of :func:`evaluate_local_command`.

    ``decision`` is the string the caller acts on. ``reasons`` is a list of
    human-readable triggers for the audit log (ticket #07 AC: judgements are
    recorded).
    """

    decision: str
    reasons: List[str] = field(default_factory=list)
    # Canonical host paths that this command is expected to modify.  The bash
    # wrapper uses these only after the policy decision has allowed/confirmed
    # the command, to build a one-shot OS-sandbox writable set.  Read operands
    # (for example the source of ``cp``) must never appear here.
    write_paths: List[str] = field(default_factory=list)

    def __bool__(self) -> bool:  # allow `if result:` truthiness on allow
        return self.decision == ALLOW
