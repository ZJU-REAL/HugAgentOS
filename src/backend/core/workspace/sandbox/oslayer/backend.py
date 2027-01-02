"""Backend contract and platform selection for the OS sandbox layer."""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from typing import Mapping, Optional

from core.workspace.sandbox.oslayer.models import PolicyContext, ResolvedFileSystem, SandboxPolicy

from .errors import SandboxUnavailableError, SandboxUnenforceableError


@dataclass(frozen=True)
class SandboxLaunch:
    """Confined launch: either an argv_prefix (+ env) or a Windows spawn_plan."""

    backend: str
    argv_prefix: tuple[str, ...] = ()
    env: Mapping[str, str] = field(default_factory=dict)
    spawn_plan: Optional[Mapping[str, object]] = None

    def to_json(self) -> dict[str, object]:
        return {
            "backend": self.backend,
            "argv_prefix": list(self.argv_prefix),
            "env": dict(self.env),
            "spawn_plan": dict(self.spawn_plan) if self.spawn_plan is not None else None,
        }


class SandboxBackend:
    """Resolve once, check availability and enforceability, then build launch."""

    name = ""

    def unavailable_reason(self) -> str:  # pragma: no cover - overridden
        raise NotImplementedError

    def build(self, policy: SandboxPolicy, context: PolicyContext) -> SandboxLaunch:
        unavailable = self.unavailable_reason()
        if unavailable:
            raise SandboxUnavailableError(unavailable)
        resolved = policy.filesystem.resolve(context)
        unenforceable = self._unenforceable(resolved, policy)
        if unenforceable:
            raise SandboxUnenforceableError(unenforceable)
        return self._build_launch(resolved, policy, context)

    def _unenforceable(self, resolved: ResolvedFileSystem, policy: SandboxPolicy) -> str:
        return ""

    def _build_launch(
        self, resolved: ResolvedFileSystem, policy: SandboxPolicy, context: PolicyContext,
    ) -> SandboxLaunch:  # pragma: no cover - overridden
        raise NotImplementedError


def current_platform() -> str:
    if sys.platform == "darwin":
        return "macos"
    if sys.platform == "win32":
        return "windows"
    return "linux" if sys.platform.startswith("linux") else sys.platform


def get_platform_backend(platform: Optional[str] = None) -> Optional[SandboxBackend]:
    target = platform or current_platform()
    if target == "macos":
        from .seatbelt import SeatbeltBackend
        return SeatbeltBackend()
    if target == "linux":
        from .bwrap import BubblewrapBackend
        return BubblewrapBackend()
    if target == "windows":
        from .windows_token import WindowsLowIntegrityBackend
        return WindowsLowIntegrityBackend()
    return None


def unavailable_reason(platform: Optional[str] = None) -> str:
    target = platform or current_platform()
    backend = get_platform_backend(target)
    return f"当前平台 {target} 没有可用的沙箱后端" if backend is None else backend.unavailable_reason()


def build_launch(
    policy: SandboxPolicy, context: PolicyContext, *, platform: Optional[str] = None,
) -> SandboxLaunch:
    target = platform or current_platform()
    backend = get_platform_backend(target)
    if backend is None:
        raise SandboxUnavailableError(f"当前平台 {target} 没有可用的沙箱后端")
    return backend.build(policy, context)


__all__ = [
    "SandboxBackend", "SandboxLaunch", "build_launch",
    "current_platform", "get_platform_backend", "unavailable_reason",
]
