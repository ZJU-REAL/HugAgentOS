"""Windows backend: low-integrity token and per-root label plan builder."""

from __future__ import annotations

import os

from core.workspace.sandbox.oslayer.models import (
    AccessMode,
    PolicyContext,
    ResolvedFileSystem,
    SandboxPolicy,
)

from .backend import SandboxBackend, SandboxLaunch
from .errors import SandboxUnavailableError
from .paths import is_within
from .windows_runtime import root_key

SCRATCH_DIRNAME = "sandbox_scratch"


def scratch_directory(state_dir: str) -> str:
    return os.path.join(state_dir, SCRATCH_DIRNAME)


def _real_key(path: str) -> str:
    return root_key(os.path.realpath(path))


def _reading_boundary(resolved: ResolvedFileSystem, scratch: str) -> tuple[list[str], list[str]]:
    access = {_real_key(entry.path): entry.access for entry in resolved.entries}
    open_keys = {key for key, mode in access.items() if mode is not AccessMode.DENY} | {_real_key(scratch)}
    no_read, readable, seen = [], [], set()

    def visit(path: str) -> None:
        key = _real_key(path)
        if key in seen or key != root_key(path):
            return
        seen.add(key)
        if key in open_keys:
            if access.get(key) is AccessMode.READ:
                readable.append(path)
        elif any(is_within(other, key) for other in open_keys):
            for child in os.scandir(path):
                visit(child.path)
        else:
            no_read.append(path)

    for entry in resolved.entries:
        if entry.access is AccessMode.DENY and os.path.exists(entry.path):
            visit(os.path.realpath(entry.path))
    return no_read, readable


def build_plan(resolved: ResolvedFileSystem, context: PolicyContext) -> dict:
    if not context.state_dir:
        raise SandboxUnavailableError("Windows 沙箱需要 state_dir 来记录已打标签的目录")
    writable: list[dict] = []
    wants_scratch = False
    for access_root in resolved.roots_for(AccessMode.WRITE):
        if access_root.ephemeral:
            wants_scratch = True
            continue
        read_only = [
            *access_root.read_only_subpaths,
            *(os.path.join(access_root.root, name) for name in access_root.protected_metadata_names),
        ]
        writable.append({"path": access_root.root, "read_only": [p for p in read_only if os.path.exists(p)]})

    scratch = scratch_directory(context.state_dir)
    no_read, readable = _reading_boundary(resolved, scratch)
    plan: dict = {"state_dir": context.state_dir, "writable_roots": writable, "readable": readable, "no_read": no_read}
    if wants_scratch:
        writable.append({"path": scratch, "read_only": []})
        plan["scratch_dir"] = scratch
    return plan


class WindowsLowIntegrityBackend(SandboxBackend):
    name = "windows_low_integrity"

    def unavailable_reason(self) -> str:
        return ""

    def _unenforceable(self, resolved: ResolvedFileSystem, policy: SandboxPolicy) -> str:
        if not policy.network.is_enabled:
            return "Windows 低完整性沙箱无法在不提权的情况下阻断网络（需要管理员权限的网络过滤平台），已拒绝执行"
        return ""

    def _build_launch(
        self, resolved: ResolvedFileSystem, policy: SandboxPolicy, context: PolicyContext,
    ) -> SandboxLaunch:
        return SandboxLaunch(backend=self.name, spawn_plan=build_plan(resolved, context))


__all__ = ["SCRATCH_DIRNAME", "WindowsLowIntegrityBackend", "build_plan", "scratch_directory"]
