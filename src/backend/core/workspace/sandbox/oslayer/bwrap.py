"""Linux backend: bubblewrap mount and namespace sandbox."""

from __future__ import annotations

import os
import shutil
import stat
from dataclasses import replace
from pathlib import Path
from typing import Iterable

from core.workspace.sandbox.oslayer.models import (
    AccessMode,
    NetworkPolicy,
    PolicyContext,
    ResolvedEntry,
    ResolvedFileSystem,
    SandboxPolicy,
)
from core.workspace.sandbox.oslayer.paths import is_within, parents_between, path_depth

from .backend import SandboxBackend, SandboxLaunch

BWRAP_EXECUTABLE = "bwrap"
BUNDLED_BWRAP_RELATIVE_PATH = os.path.join("resources", "sandbox", BWRAP_EXECUTABLE)
_DENIED_DIR_PERMS_OPAQUE = "000"
_DENIED_DIR_PERMS_TRAVERSABLE = "111"
_NULL_DEVICE = "/dev/null"


def bundled_bwrap_path() -> str:
    return str(Path(__file__).resolve().parents[4] / BUNDLED_BWRAP_RELATIVE_PATH)


def resolve_bwrap() -> str:
    """Prefer system bwrap; fall back to the bundled executable."""
    system = shutil.which(BWRAP_EXECUTABLE)
    if system:
        return system
    bundled = bundled_bwrap_path()
    return bundled if os.access(bundled, os.X_OK) else ""


def _first_missing_component(path: str) -> str:
    current = path
    while not os.path.exists(parent := os.path.dirname(current)):
        current = parent
    return current


def _rewritable_link(path: str, roots: Iterable[str]) -> bool:
    while (parent := os.path.dirname(path)) != path:
        if os.path.islink(path) and any(is_within(os.path.realpath(parent), r) for r in roots):
            return True
        path = parent
    return False


def _read_only_mount(path: str) -> list[str]:
    if os.path.islink(path):
        return ["--ro-bind", _NULL_DEVICE, path]
    if os.path.exists(path):
        return ["--ro-bind", path, path]
    missing = _first_missing_component(path)
    return ["--perms", "555", "--tmpfs", missing, "--remount-ro", missing]


def _listening_sockets() -> list[str]:
    try:
        table = Path("/proc/net/unix").read_text(encoding="utf-8", errors="surrogateescape")
    except OSError:
        return []
    found: dict[str, None] = {}
    for line in table.splitlines()[1:]:
        fields = line.split(None, 7)
        if len(fields) == 8 and fields[7].startswith("/"):
            path = os.path.realpath(fields[7])
            try:
                if stat.S_ISSOCK(os.stat(path).st_mode) and os.access(path, os.W_OK):
                    found[path] = None
            except OSError:
                continue
    return sorted(found)


def _container(entries: Iterable[ResolvedEntry], path: str) -> ResolvedEntry | None:
    found = None
    for entry in entries:
        if entry.path != path and is_within(path, entry.path):
            found = entry
    return found


def _plan(resolved: ResolvedFileSystem) -> list[ResolvedEntry]:
    writable = [os.path.realpath(r.root) for r in resolved.roots_for(AccessMode.WRITE) if not r.ephemeral]
    plan: dict[str, ResolvedEntry] = {}
    for entry in resolved.entries:
        path = os.path.realpath(entry.path)
        if entry.access is AccessMode.WRITE and not entry.ephemeral:
            if not os.path.exists(path) or _rewritable_link(entry.path, writable):
                continue
        current = plan.get(path)
        if current is None or entry.access.precedence > current.access.precedence:
            plan[path] = replace(entry, path=path)
    return sorted(plan.values(), key=lambda entry: (path_depth(entry.path), entry.path))


def _mount_args(
    plan: list[ResolvedEntry],
    protected_names: Iterable[str],
    sockets: Iterable[str] = (),
    masked_sockets: Iterable[str] = (),
) -> list[str]:
    mounts: dict[str, list[str]] = {}
    pinned: dict[str, None] = {}
    frozen: list[str] = []
    opened = {other.path for other in plan if other.access is AccessMode.WRITE}
    non_denied = (*(other.path for other in plan if other.access is not AccessMode.DENY), *sockets)

    for entry in plan:
        path = entry.path
        container = _container(plan, path)
        in_writable = container is not None and container.access is AccessMode.WRITE
        if in_writable and not container.ephemeral and entry.access is not AccessMode.WRITE:
            pinned.update(dict.fromkeys(filter(os.path.isdir, parents_between(path, container.path))))
        if entry.access is AccessMode.WRITE:
            if entry.ephemeral:
                mounts[path] = ["--tmpfs", path]
                continue
            mounts[path] = ["--bind", path, path]
            for name in protected_names:
                target = os.path.join(path, name)
                if target not in opened:
                    mounts[target] = _read_only_mount(target)
        elif entry.access is AccessMode.READ:
            if in_writable and not container.ephemeral:
                mounts[path] = _read_only_mount(path)
            elif path != os.sep and os.path.exists(path):
                mounts[path] = ["--ro-bind", path, path]
        elif os.path.isdir(path):
            reopened = any(is_within(other, path) for other in non_denied)
            perms = _DENIED_DIR_PERMS_TRAVERSABLE if reopened else _DENIED_DIR_PERMS_OPAQUE
            mounts[path] = ["--perms", perms, "--tmpfs", path]
            frozen.append(path)
        elif os.path.exists(path) or (in_writable and not container.ephemeral):
            mounts[path] = ["--ro-bind", _NULL_DEVICE, path]

    for path in masked_sockets:
        container = _container(plan, path)
        if container is None or not (container.ephemeral or container.access is AccessMode.DENY):
            mounts[path] = ["--ro-bind", _NULL_DEVICE, path]
    for path in sockets:
        mounts[path] = ["--bind", path, path]
    for path in pinned:
        mounts.setdefault(path, ["--bind", path, path])
    args = [arg for path in sorted(mounts, key=lambda item: (path_depth(item), item)) for arg in mounts[path]]
    for path in frozen:
        args += ["--remount-ro", path]
    return args


class BubblewrapBackend(SandboxBackend):
    name = "bwrap"

    def unavailable_reason(self) -> str:
        if not resolve_bwrap():
            return (
                f"本机缺少 Linux 沙箱运行器 {BWRAP_EXECUTABLE}（bubblewrap），"
                "本发行版也没有自带一份；请用系统包管理器安装 bubblewrap 后重试"
            )
        return ""

    def _build_launch(
        self, resolved: ResolvedFileSystem, policy: SandboxPolicy, context: PolicyContext,
    ) -> SandboxLaunch:
        args = [resolve_bwrap(), "--ro-bind", "/", "/", "--dev", "/dev"]
        plan = _plan(resolved)
        sockets = [os.path.realpath(path) for path in context.local_sockets if os.path.exists(path)]
        masked = [] if policy.network.is_enabled else [p for p in _listening_sockets() if p not in sockets]
        args += _mount_args(plan, resolved.protected_metadata_names, sockets, masked)
        args += self._namespace_args(policy.network)
        args.append("--")
        return SandboxLaunch(backend=self.name, argv_prefix=tuple(args))

    def _namespace_args(self, network: NetworkPolicy) -> list[str]:
        args = ["--new-session", "--die-with-parent", "--unshare-user", "--unshare-pid", "--unshare-ipc", "--proc", "/proc"]
        if not network.is_enabled:
            args.append("--unshare-net")
        return args


__all__ = [
    "BUNDLED_BWRAP_RELATIVE_PATH", "BWRAP_EXECUTABLE", "BubblewrapBackend",
    "bundled_bwrap_path", "resolve_bwrap",
]
