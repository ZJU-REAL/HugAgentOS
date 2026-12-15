"""Platform-neutral sandbox policy model.

This is the single description of "what may this command touch", shared by every
platform backend. It is a port of the Codex sandbox permission model
(``codex-rs/protocol/src/permissions.rs``, Apache-2.0) so the three backends can
be written the way Codex writes them: a *closed* policy that lists what is
allowed, rather than an open one that subtracts a few denials.

Two dimensions, both first-class:

* **Filesystem** — an ordered set of entries, each mapping a path to
  :class:`AccessMode` (``read`` / ``write`` / ``deny``). Entries are resolved by
  *path specificity*: a broader entry is applied first and a narrower one
  overrides it, so ``/repo = write``, ``/repo/a = deny``, ``/repo/a/b = write``
  means exactly what it reads like. At equal specificity the more restrictive
  mode wins (``deny`` > ``write`` > ``read``).
* **Network** — ``restricted`` or ``enabled``. Backends that cannot enforce a
  restriction raise instead of ignoring it.

Paths may be literal absolute paths or one of the :class:`SpecialPath` tokens,
which are resolved against a :class:`PolicyContext` at build time.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional, Sequence

from core.sandbox.oslayer.errors import SandboxPolicyError
from core.sandbox.oslayer.paths import filesystem_root, is_within, normalize_logical, path_depth


class AccessMode(str, Enum):
    """What a filesystem entry grants.

    ``WRITE`` implies ``READ``; ``DENY`` removes both. When two entries of equal
    specificity target the same path they are compared by conflict precedence
    rather than by breadth, so the more restrictive one wins.
    """

    READ = "read"
    WRITE = "write"
    DENY = "deny"

    @property
    def can_read(self) -> bool:
        return self is not AccessMode.DENY

    @property
    def precedence(self) -> int:
        return _ACCESS_PRECEDENCE[self]


_ACCESS_PRECEDENCE = {AccessMode.READ: 0, AccessMode.WRITE: 1, AccessMode.DENY: 2}


class SpecialPath(str, Enum):
    """Symbolic path tokens resolved against a :class:`PolicyContext`.

    ``ROOT`` is the whole filesystem. The two temp tokens exist because "may
    write scratch files" is a decision the policy owner makes, not a courtesy
    the backend grants on its own.
    """

    ROOT = "root"
    TMPDIR = "tmpdir"
    SLASH_TMP = "slash_tmp"


class NetworkPolicy(str, Enum):
    RESTRICTED = "restricted"
    ENABLED = "enabled"

    @property
    def is_enabled(self) -> bool:
        return self is NetworkPolicy.ENABLED


@dataclass(frozen=True)
class PolicyContext:
    """Executor-owned facts needed to resolve a policy's symbolic paths.

    ``protected_metadata_names`` are basenames that stay read-only inside every
    writable root — the directories that describe the project's own authority
    (version control metadata, agent instructions, the agent's own home). The
    caller supplies them because their names come from the caller's deployment,
    not from this layer.

    ``state_dir`` is where a backend may keep per-host state it must remember
    between runs. Only the Windows backend needs it today, to remember which
    folders currently carry its integrity label and to house the private
    scratch directory.
    """

    temp_dirs: tuple[str, ...] = ()
    protected_metadata_names: tuple[str, ...] = ()
    state_dir: Optional[str] = None
    # Unix sockets the command may connect to even when its network is restricted: local
    # services that act inside the command's own sandbox (the desktop render relay's host).
    local_sockets: tuple[str, ...] = ()

    def resolve_special(self, special: SpecialPath) -> tuple[str, ...]:
        if special is SpecialPath.ROOT:
            return (filesystem_root(),)
        if special is SpecialPath.TMPDIR:
            if not self.temp_dirs:
                raise SandboxPolicyError("策略引用了临时目录，但执行上下文没有提供")
            return tuple(normalize_logical(temp) for temp in self.temp_dirs)
        return (normalize_logical("/tmp"),)


@dataclass(frozen=True)
class FileSystemEntry:
    """One path → access-mode rule.

    Exactly one of ``path`` / ``special`` is set. ``skip_if_missing`` marks an
    entry that describes a path which may legitimately not exist yet; backends
    drop it rather than materializing a placeholder.

    ``ephemeral`` marks a write root that exists only as scratch space for this
    command. A backend that can provide private storage should — handing out the
    host's shared temp directory instead would open a write channel between the
    sandbox and every other process on the machine, which is not what "the
    command may write scratch files" was meant to grant.
    """

    access: AccessMode
    path: Optional[str] = None
    special: Optional[SpecialPath] = None
    skip_if_missing: bool = False
    ephemeral: bool = False

    def __post_init__(self) -> None:
        if (self.path is None) == (self.special is None):
            raise SandboxPolicyError("文件系统策略条目必须且只能给出 path 或 special 之一")

    def resolve(self, context: PolicyContext) -> tuple[str, ...]:
        if self.special is not None:
            return context.resolve_special(self.special)
        return (normalize_logical(self.path or ""),)


@dataclass(frozen=True)
class ResolvedEntry:
    """A policy entry with its symbolic path expanded to one absolute path."""

    path: str
    access: AccessMode
    ephemeral: bool = False


@dataclass(frozen=True)
class AccessRoot:
    """A root a backend has to express, with the carve-outs that apply inside it.

    ``read_only_subpaths`` and ``denied_subpaths`` are the narrower entries that
    override this root. ``protected_metadata_names`` are basenames that must stay
    read-only anywhere directly inside the root.
    """

    root: str
    read_only_subpaths: tuple[str, ...] = ()
    denied_subpaths: tuple[str, ...] = ()
    protected_metadata_names: tuple[str, ...] = ()
    ephemeral: bool = False


@dataclass(frozen=True)
class ResolvedFileSystem:
    """The backend-facing view of a filesystem policy resolved for one run.

    Paths are unique and ordered from broadest to narrowest, so an entry's own
    ``access`` is the mode that applies at its path.
    """

    entries: tuple[ResolvedEntry, ...]
    protected_metadata_names: tuple[str, ...]

    def roots_for(self, access: AccessMode) -> tuple[AccessRoot, ...]:
        """Roots whose *own* effective mode is ``access``, with their carve-outs.

        A write root is also a read root; asking for :attr:`AccessMode.READ`
        therefore returns every root the command may read, write roots included.
        """
        roots: list[AccessRoot] = []
        for entry in self.entries:
            if entry.access is not access and not (
                access is AccessMode.READ and entry.access.can_read
            ):
                continue
            inside = [
                other
                for other in self.entries
                if other is not entry and is_within(other.path, entry.path)
            ]
            denied = [other.path for other in inside if other.access is AccessMode.DENY]
            read_only = [
                other.path
                for other in inside
                if access is AccessMode.WRITE and other.access is AccessMode.READ
            ]
            roots.append(
                AccessRoot(
                    root=entry.path,
                    read_only_subpaths=tuple(read_only),
                    denied_subpaths=tuple(denied),
                    protected_metadata_names=(
                        self._protected_names_for(entry.path)
                        if access is AccessMode.WRITE and not entry.ephemeral
                        else ()
                    ),
                    ephemeral=entry.ephemeral,
                )
            )
        return tuple(roots)

    def _protected_names_for(self, root: str) -> tuple[str, ...]:
        """Protected basenames that no entry explicitly opens for writing.

        An entry naming ``<root>/.git`` directly is a deliberate choice by the
        policy author and is honoured; the protection only covers the names
        nobody asked to open up.
        """
        explicit = {entry.path for entry in self.entries if entry.access is AccessMode.WRITE}
        names = [
            name
            for name in self.protected_metadata_names
            if os.path.join(root, name) not in explicit
        ]
        return tuple(dict.fromkeys(names))


@dataclass(frozen=True)
class FileSystemPolicy:
    """Filesystem dimension of a sandbox policy."""

    entries: tuple[FileSystemEntry, ...] = ()

    def resolve(self, context: PolicyContext) -> ResolvedFileSystem:
        resolved: list[ResolvedEntry] = []
        for entry in self.entries:
            for path in entry.resolve(context):
                if entry.skip_if_missing and not os.path.exists(path):
                    continue
                resolved.append(
                    ResolvedEntry(
                        path=path,
                        access=entry.access,
                        ephemeral=entry.ephemeral,
                    )
                )
        deduped: dict[str, ResolvedEntry] = {}
        for entry in resolved:
            existing = deduped.get(entry.path)
            if existing is None or entry.access.precedence > existing.access.precedence:
                deduped[entry.path] = entry
        ordered = sorted(deduped.values(), key=lambda item: (path_depth(item.path), item.path))
        return ResolvedFileSystem(
            entries=tuple(ordered), protected_metadata_names=context.protected_metadata_names
        )


@dataclass(frozen=True)
class SandboxPolicy:
    """The complete confinement request: filesystem plus network."""

    filesystem: FileSystemPolicy = field(default_factory=FileSystemPolicy)
    network: NetworkPolicy = NetworkPolicy.RESTRICTED


def build_filesystem_policy(
    *,
    writable_roots: Sequence[str],
    readable_roots: Sequence[str] = (),
    denied_paths: Sequence[str] = (),
    writable_temp: bool = True,
) -> FileSystemPolicy:
    """Assemble a restricted filesystem policy from a caller's access decision.

    The parameters are the vocabulary the permission layer already speaks —
    which folders the user authorized for writing, which for reading only, which
    paths are off-limits — so callers never hand-build entry lists. Everything
    not denied is readable.
    """
    entries = [FileSystemEntry(access=AccessMode.READ, special=SpecialPath.ROOT)]
    for root in readable_roots:
        entries.append(FileSystemEntry(access=AccessMode.READ, path=root))
    for root in writable_roots:
        entries.append(FileSystemEntry(access=AccessMode.WRITE, path=root))
    if writable_temp:
        entries.append(
            FileSystemEntry(access=AccessMode.WRITE, special=SpecialPath.TMPDIR, ephemeral=True)
        )
        entries.append(
            FileSystemEntry(
                access=AccessMode.WRITE,
                special=SpecialPath.SLASH_TMP,
                skip_if_missing=True,
                ephemeral=True,
            )
        )
    for path in denied_paths:
        entries.append(FileSystemEntry(access=AccessMode.DENY, path=path))
    return FileSystemPolicy(entries=tuple(entries))
