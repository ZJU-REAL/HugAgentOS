"""Linux backend: bubblewrap mount namespaces.

Ported from Codex's ``codex-rs/linux-sandbox/src/bwrap.rs`` (Apache-2.0), which
is the backend Codex defaults to on Linux. The shape of the sandbox:

* the filesystem starts read-only (``--ro-bind / /``) with a minimal ``/dev``
  mounted before anything else, so explicit ``/dev/*`` grants stay visible;
* the policy's entries are mounted from broadest to narrowest, so a narrower
  rule always lands on top of the broader one it overrides: writable roots with
  ``--bind``, read-only paths inside them with ``--ro-bind``, and denied paths as
  an empty, unreadable mount — a locked-down ``tmpfs`` for directories,
  ``/dev/null`` for anything else;
* user, PID and IPC namespaces are always unshared, and the network namespace is
  unshared whenever the policy restricts the network. Socket files are masked one
  by one then, since a network namespace does not cover them; one created after
  the command starts stays reachable. Bubblewrap sets
  ``PR_SET_NO_NEW_PRIVS`` itself for unprivileged sandboxes, so there is nothing
  to add there.
"""

from __future__ import annotations

import os
import shutil
import stat
from dataclasses import replace
from pathlib import Path
from typing import Iterable

from core.sandbox.oslayer.models import (
    AccessMode,
    NetworkPolicy,
    PolicyContext,
    ResolvedEntry,
    ResolvedFileSystem,
    SandboxPolicy,
)
from core.sandbox.oslayer.paths import is_within, parents_between, path_depth

from .backend import SandboxBackend, SandboxLaunch

BWRAP_EXECUTABLE = "bwrap"

# Where a build may place a bubblewrap it ships itself, relative to the backend
# package root. Codex does the same thing with ``codex-resources/bwrap``: a
# machine whose distribution has no bubblewrap package, or whose user cannot
# install one, otherwise has no way to run a shell command at all.
BUNDLED_BWRAP_RELATIVE_PATH = os.path.join("resources", "sandbox", BWRAP_EXECUTABLE)


def bundled_bwrap_path() -> str:
    """Absolute path of the bubblewrap this build ships, shipped or not."""
    package_root = Path(__file__).resolve().parents[3]
    return str(package_root / BUNDLED_BWRAP_RELATIVE_PATH)


def resolve_bwrap() -> str:
    """The bubblewrap this host will use, or ``""`` when there is none.

    The system's own copy wins. It is the one the distribution keeps patched,
    and preferring it means a security update reaches the sandbox without us
    shipping a new build. The bundled copy is the answer for hosts that have
    none — not a preference.
    """
    system = shutil.which(BWRAP_EXECUTABLE)
    if system:
        return system
    bundled = bundled_bwrap_path()
    return bundled if os.access(bundled, os.X_OK) else ""


# Bubblewrap masks a denied directory by mounting an empty tmpfs over it. `000`
# hides it completely; `111` leaves it traversable, which is required when a
# writable descendant has been explicitly re-opened underneath.
_DENIED_DIR_PERMS_OPAQUE = "000"
_DENIED_DIR_PERMS_TRAVERSABLE = "111"
_NULL_DEVICE = "/dev/null"


def _first_missing_component(path: str) -> str:
    """Shallowest ancestor of ``path`` (or ``path`` itself) that does not exist.

    Freezing that component is what stops a command from creating the whole
    missing chain and then writing inside it.
    """
    current = path
    while not os.path.exists(parent := os.path.dirname(current)):
        current = parent
    return current


def _rewritable_link(path: str, roots: Iterable[str]) -> bool:
    """Whether ``path`` runs through a symlink a command could itself repoint."""
    while (parent := os.path.dirname(path)) != path:
        if os.path.islink(path) and any(is_within(os.path.realpath(parent), r) for r in roots):
            return True
        path = parent
    return False


def _read_only_mount(path: str) -> list[str]:
    """Make one path read-only inside an already-writable root."""
    if os.path.islink(path):
        # The link itself must not be replaceable, and its target is not
        # what the policy named. Mask it outright.
        return ["--ro-bind", _NULL_DEVICE, path]
    if os.path.exists(path):
        return ["--ro-bind", path, path]
    missing = _first_missing_component(path)
    # Nothing is there yet; freeze the shallowest missing component so the
    # command cannot create it and then write inside it.
    return ["--perms", "555", "--tmpfs", missing, "--remount-ro", missing]


def _listening_sockets() -> list[str]:
    """Path-bound Unix sockets on this host that the user could connect to."""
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
    """The narrowest entry strictly above ``path``; ``entries`` run broad to narrow."""
    found = None
    for entry in entries:
        if entry.path != path and is_within(path, entry.path):
            found = entry
    return found


def _plan(resolved: ResolvedFileSystem) -> list[ResolvedEntry]:
    """The policy's entries on real host paths, broadest first.

    A mount lands on a link's target, so every path is resolved here. The one
    link never followed is one another writable root lets a command rewrite:
    granting its target would hand over whatever the last command pointed it at.
    """
    writable = [
        os.path.realpath(root.root)
        for root in resolved.roots_for(AccessMode.WRITE)
        if not root.ephemeral
    ]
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
    """One pass from broad to narrow, so a narrower rule always lands on top."""
    mounts: dict[str, list[str]] = {}
    pinned: dict[str, None] = {}
    frozen: list[str] = []

    def pin(path: str, root: str) -> None:
        # A mount point cannot be renamed. Without this the command could move a
        # directory between the root and a carve-out, leaving the next command's
        # rule naming a path the protected files are no longer at.
        pinned.update(dict.fromkeys(filter(os.path.isdir, parents_between(path, root))))

    for entry in plan:
        path = entry.path
        container = _container(plan, path)
        in_writable = container is not None and container.access is AccessMode.WRITE
        if in_writable and not container.ephemeral and entry.access is not AccessMode.WRITE:
            pin(path, container.path)
        if entry.access is AccessMode.WRITE:
            if entry.ephemeral:
                # Private scratch: a fresh tmpfs, not the host's shared temp directory.
                mounts[path] = ["--tmpfs", path]
                continue
            mounts[path] = ["--bind", path, path]
            opened = {other.path for other in plan if other.access is AccessMode.WRITE}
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
            reopened = any(
                is_within(other, path)
                for other in (
                    *(other.path for other in plan if other.access is not AccessMode.DENY),
                    *sockets,
                )
            )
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
    args = [
        argument
        for path in sorted(mounts, key=lambda item: (path_depth(item), item))
        for argument in mounts[path]
    ]
    # Last, because bubblewrap cannot create a mount point under a directory it
    # has already remounted read-only.
    for path in frozen:
        args += ["--remount-ro", path]
    return args


class BubblewrapBackend(SandboxBackend):
    """Confines a command in a bubblewrap mount + namespace sandbox."""

    name = "bwrap"

    def unavailable_reason(self) -> str:
        if not resolve_bwrap():
            return (
                f"本机缺少 Linux 沙箱运行器 {BWRAP_EXECUTABLE}（bubblewrap），"
                "本发行版也没有自带一份；请用系统包管理器安装 bubblewrap 后重试"
            )
        return ""

    def _build_launch(
        self,
        resolved: ResolvedFileSystem,
        policy: SandboxPolicy,
        context: PolicyContext,
    ) -> SandboxLaunch:
        args = [resolve_bwrap(), "--ro-bind", "/", "/", "--dev", "/dev"]
        plan = _plan(resolved)
        sockets = [os.path.realpath(path) for path in context.local_sockets if os.path.exists(path)]
        masked: list[str] = []
        if not policy.network.is_enabled:
            # --unshare-net cuts TCP and abstract sockets, but a socket file stays
            # connectable even on a read-only mount: hide every other one.
            masked = [path for path in _listening_sockets() if path not in sockets]
        args += _mount_args(plan, resolved.protected_metadata_names, sockets, masked)
        args += self._namespace_args(policy.network)
        args.append("--")
        return SandboxLaunch(backend=self.name, argv_prefix=tuple(args))

    def _namespace_args(self, network: NetworkPolicy) -> list[str]:
        args = [
            "--new-session",
            "--die-with-parent",
            "--unshare-user",
            "--unshare-pid",
            "--unshare-ipc",
            "--proc",
            "/proc",
        ]
        if not network.is_enabled:
            args.append("--unshare-net")
        return args


__all__ = [
    "BUNDLED_BWRAP_RELATIVE_PATH",
    "BWRAP_EXECUTABLE",
    "BubblewrapBackend",
    "bundled_bwrap_path",
    "resolve_bwrap",
]
