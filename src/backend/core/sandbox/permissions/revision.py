"""Authorization facts resolved once and reused until a grant write moves their stamp.

A run resolves who may do what when it is assembled. Before each tool call it
only compares :func:`authorization_stamp` with the stamp its facts were resolved
at; the facts are recomputed when, and only when, a write that could revoke them
was committed in between (:mod:`core.db.access_revision`,
:mod:`core.db.capability_revision`) or this process refreshed its capability
caches (the desktop device catalog changes through that refresh).
"""

from __future__ import annotations

import functools
import threading
from dataclasses import dataclass, field
from typing import Any, Optional

from core.db.capability_revision import RevisionMemo


@dataclass
class _LocalGeneration:
    value: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)

    def bump(self) -> None:
        with self.lock:
            self.value += 1


_LOCAL = _LocalGeneration()


def _register_refresh_listener() -> None:
    from core.harness.registry.cache_invalidation import cache_invalidators

    cache_invalidators().register("after_skill_refresh", "authorization_stamp", _LOCAL.bump)


_register_refresh_listener()


def authorization_stamp() -> Optional[tuple]:
    """The current grant revisions, or None when they cannot be read.

    The access revision is read exactly (one primary-key query, never on the
    event loop), so a revocation committed by any worker is seen by the next
    tool call. The capability part is the observation the capability catalog
    caches are themselves keyed by (refreshed at most once a second, at once
    after this worker's own write): facts recomputed under a stamp therefore
    always come from caches at that same revision. None never matches, so
    callers recompute.
    """
    from core.db import access_revision
    from core.db.capability_revision import current_revision
    from core.db.engine import SessionLocal

    capability = current_revision()
    if capability is None:
        return None
    try:
        with SessionLocal() as db:
            access = access_revision.read_revision(db)
    except Exception:  # noqa: BLE001 - unreadable revision: recompute, never trust
        return None
    return capability, access, _LOCAL.value


@dataclass(frozen=True)
class DispatchFacts:
    """What one tool dispatch is decided on, read in a single worker-thread step.

    Each field holds its value or the exception raised while reading it, so the
    decision on the event loop chooses how a failure is reported. ``runtime``
    carries the live account preset; ``scope`` is the project scope verdict and
    ``intents`` the governed tool's resolved intents (both None for a tool the
    registry does not govern, ``scope`` also without a project scope).
    """

    runtime: Any
    scope: Any = None
    intents: Any = None

    def checked_runtime(self):
        if isinstance(self.runtime, BaseException):
            raise self.runtime
        return self.runtime


@dataclass
class RunAuthorization:
    """A run's stored authorization facts: account preset and project scope access."""

    account: RevisionMemo[Any] = field(
        default_factory=lambda: RevisionMemo(keep=lambda policy: policy.settled)
    )
    scope: RevisionMemo[Any] = field(default_factory=RevisionMemo)
    def scope_verdict(self, stamp, scope, actor):
        """The verdict for this dispatch; a local folder is checked live (blocking)."""
        from core.projects.source import read_scope_access, scope_verdict

        actor = actor or ""
        access = self.scope.get(stamp, (scope, actor), lambda: read_scope_access(scope, actor))
        return scope_verdict(scope, actor, access)

    @staticmethod
    def needs_facts(runtime) -> bool:
        """Whether a dispatch reads stored facts (else it is decided without I/O)."""
        return account_owned(runtime) or runtime.project_scope is not None

    def prepare(self, runtime, spec=None, args=None, *, account: bool = True) -> DispatchFacts:
        """Read everything one dispatch is decided on, against one stamp (blocking).

        ``account`` refreshes the account-owned preset; ``spec``/``args`` are the
        governed tool and its arguments (None: only the account is checked).
        Path resolution can read project folders, so it belongs here too.
        """
        stamp = functools.cache(authorization_stamp)
        if account and account_owned(runtime):
            from core.sandbox.permissions import account as accounts
            from core.sandbox.permissions.approval import resolve_runtime

            key = (runtime.user_id, runtime.chat_id)

            def current_mode():
                policy = self.account.get(stamp(), key, lambda: accounts.account_policy(*key))
                return policy.current_mode()

            try:
                runtime = resolve_runtime(runtime, current_mode)
            except Exception as exc:  # noqa: BLE001 - the hook reports it as a policy failure
                return DispatchFacts(exc)
        if spec is None:
            return DispatchFacts(runtime)
        verdict = None
        if runtime.project_scope is not None:
            try:
                verdict = self.scope_verdict(stamp(), runtime.project_scope, runtime.user_id)
            except Exception as exc:  # noqa: BLE001 - fails the dispatch closed in authorize
                verdict = exc
        try:
            intents = tuple(spec.resolver(args, runtime))
        except Exception as exc:  # noqa: BLE001 - fails the dispatch closed in authorize
            intents = exc
        return DispatchFacts(runtime, verdict, intents)


def account_owned(runtime) -> bool:
    """Whether the run answers prompts with its owner's live account preset."""
    return bool(runtime.account_approver) and not runtime.default_allow
