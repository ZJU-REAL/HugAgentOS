"""Platform-neutral sandbox policy model (filesystem + network)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional, Sequence

from core.workspace.sandbox.oslayer.errors import SandboxPolicyError
from core.workspace.sandbox.oslayer.paths import (
    filesystem_root,
    is_within,
    normalize_logical,
    path_depth,
)


class AccessMode(str, Enum):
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
    temp_dirs: tuple[str, ...] = ()
    protected_metadata_names: tuple[str, ...] = ()
    state_dir: Optional[str] = None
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
    path: str
    access: AccessMode
    ephemeral: bool = False


@dataclass(frozen=True)
class AccessRoot:
    root: str
    read_only_subpaths: tuple[str, ...] = ()
    denied_subpaths: tuple[str, ...] = ()
    protected_metadata_names: tuple[str, ...] = ()
    ephemeral: bool = False


@dataclass(frozen=True)
class ResolvedFileSystem:
    entries: tuple[ResolvedEntry, ...]
    protected_metadata_names: tuple[str, ...]

    def roots_for(self, access: AccessMode) -> tuple[AccessRoot, ...]:
        roots: list[AccessRoot] = []
        for entry in self.entries:
            if entry.access is not access and not (access is AccessMode.READ and entry.access.can_read):
                continue
            inside = [other for other in self.entries if other is not entry and is_within(other.path, entry.path)]
            denied = tuple(other.path for other in inside if other.access is AccessMode.DENY)
            read_only = tuple(
                other.path for other in inside if access is AccessMode.WRITE and other.access is AccessMode.READ
            )
            roots.append(AccessRoot(
                root=entry.path,
                read_only_subpaths=read_only,
                denied_subpaths=denied,
                protected_metadata_names=(
                    self._protected_names_for(entry.path)
                    if access is AccessMode.WRITE and not entry.ephemeral else ()
                ),
                ephemeral=entry.ephemeral,
            ))
        return tuple(roots)

    def _protected_names_for(self, root: str) -> tuple[str, ...]:
        explicit = {entry.path for entry in self.entries if entry.access is AccessMode.WRITE}
        return tuple(dict.fromkeys(
            name for name in self.protected_metadata_names if os.path.join(root, name) not in explicit
        ))


@dataclass(frozen=True)
class FileSystemPolicy:
    entries: tuple[FileSystemEntry, ...] = ()

    def resolve(self, context: PolicyContext) -> ResolvedFileSystem:
        deduped: dict[str, ResolvedEntry] = {}
        for entry in self.entries:
            for path in entry.resolve(context):
                if entry.skip_if_missing and not os.path.exists(path):
                    continue
                resolved = ResolvedEntry(path=path, access=entry.access, ephemeral=entry.ephemeral)
                existing = deduped.get(path)
                if existing is None or resolved.access.precedence > existing.access.precedence:
                    deduped[path] = resolved
        ordered = sorted(deduped.values(), key=lambda item: (path_depth(item.path), item.path))
        return ResolvedFileSystem(entries=tuple(ordered), protected_metadata_names=context.protected_metadata_names)


@dataclass(frozen=True)
class SandboxPolicy:
    filesystem: FileSystemPolicy = field(default_factory=FileSystemPolicy)
    network: NetworkPolicy = NetworkPolicy.RESTRICTED


def build_filesystem_policy(
    *,
    writable_roots: Sequence[str],
    readable_roots: Sequence[str] = (),
    denied_paths: Sequence[str] = (),
    writable_temp: bool = True,
) -> FileSystemPolicy:
    entries = [FileSystemEntry(access=AccessMode.READ, special=SpecialPath.ROOT)]
    entries.extend(FileSystemEntry(access=AccessMode.READ, path=root) for root in readable_roots)
    entries.extend(FileSystemEntry(access=AccessMode.WRITE, path=root) for root in writable_roots)
    if writable_temp:
        entries.append(FileSystemEntry(access=AccessMode.WRITE, special=SpecialPath.TMPDIR, ephemeral=True))
        entries.append(FileSystemEntry(access=AccessMode.WRITE, special=SpecialPath.SLASH_TMP, skip_if_missing=True, ephemeral=True))
    entries.extend(FileSystemEntry(access=AccessMode.DENY, path=path) for path in denied_paths)
    return FileSystemPolicy(entries=tuple(entries))
