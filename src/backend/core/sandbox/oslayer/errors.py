"""Errors raised by the OS sandbox layer.

Every reason a command cannot be confined is an exception, so "the sandbox was not applied"
can never be a quiet outcome.
"""

from __future__ import annotations


class SandboxError(Exception):
    """Base class for every OS sandbox failure."""


class SandboxUnavailableError(SandboxError):
    """The host has no backend, or the backend's runner (``sandbox-exec``, ``bwrap``) is missing."""


class SandboxUnenforceableError(SandboxError):
    """The backend has no mechanism for a requested restriction.

    Example: a blocked network on the Windows low-integrity backend. Running anyway would
    report a confinement that is not there.
    """


class SandboxPolicyError(SandboxError):
    """The policy is malformed or cannot be resolved against its context."""


__all__ = [
    "SandboxError",
    "SandboxPolicyError",
    "SandboxUnavailableError",
    "SandboxUnenforceableError",
]
