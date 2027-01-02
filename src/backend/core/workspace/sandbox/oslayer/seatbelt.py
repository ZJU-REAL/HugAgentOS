"""macOS backend: Apple Seatbelt (closed by default)."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Iterable

from core.workspace.sandbox.oslayer.models import (
    AccessMode,
    NetworkPolicy,
    PolicyContext,
    ResolvedFileSystem,
    SandboxPolicy,
)
from core.workspace.sandbox.oslayer.paths import (
    filesystem_root,
    is_within,
    normalize_trusted_top_level_alias,
    parents_between,
    resolve_symlinks,
)

from .backend import SandboxBackend, SandboxLaunch

SEATBELT_EXECUTABLE = "/usr/bin/sandbox-exec"
_PROFILE_DIR = Path(__file__).resolve().parent / "profiles"


@lru_cache(maxsize=None)
def _profile(name: str) -> str:
    return (_PROFILE_DIR / f"{name}.sbpl").read_text(encoding="utf-8")


class _ParamTable:
    def __init__(self) -> None:
        self._names: dict[str, str] = {}

    def add(self, value: str) -> str:
        name = self._names.setdefault(value, f"PATH_{len(self._names)}")
        return f'(param "{name}")'

    @property
    def definitions(self) -> tuple[str, ...]:
        return tuple(f"-D{name}={value}" for value, name in self._names.items())


def _subtree(root: str, carve_outs: Iterable[str], params: _ParamTable) -> str:
    parts = [f"(subpath {params.add(root)})"]
    for carve_out in carve_outs:
        param = params.add(carve_out)
        parts.extend((f"(require-not (literal {param}))", f"(require-not (subpath {param}))"))
    return parts[0] if len(parts) == 1 else "(require-all " + " ".join(parts) + ")"


def _pins(paths: Iterable[str], params: _ParamTable) -> list[str]:
    return [f"(deny file-write-unlink (literal {params.add(path)}))" for path in paths]


def _network_section(network: NetworkPolicy) -> str:
    if not network.is_enabled:
        return ""
    return "(allow network-outbound)\n(allow network-inbound)\n" + _profile("network")


def _socket_section(sockets: tuple[str, ...], params: _ParamTable) -> str:
    rules: list[str] = []
    for path in sockets:
        param = params.add(path)
        rules.append(f"(allow network-outbound (remote unix-socket (path-literal {param})))")
        rules.append(f"(deny file-write* (literal {param}))")
        rules += _pins(parents_between(path, filesystem_root()), params)
    return "\n".join(rules)


class SeatbeltBackend(SandboxBackend):
    name = "seatbelt"

    def unavailable_reason(self) -> str:
        return "" if os.path.exists(SEATBELT_EXECUTABLE) else f"本机缺少 macOS 沙箱运行器 {SEATBELT_EXECUTABLE}"

    def _build_launch(
        self, resolved: ResolvedFileSystem, policy: SandboxPolicy, context: PolicyContext,
    ) -> SandboxLaunch:
        params = _ParamTable()
        sections = [
            _profile("base"),
            self._read_section(resolved, params),
            self._write_section(resolved, params),
            _network_section(policy.network),
            _socket_section(context.local_sockets, params),
            _profile("preferences"),
        ]
        profile_text = "\n".join(section for section in sections if section)
        return SandboxLaunch(backend=self.name, argv_prefix=(SEATBELT_EXECUTABLE, "-p", profile_text, *params.definitions, "--"))

    def _read_section(self, resolved: ResolvedFileSystem, params: _ParamTable) -> str:
        denied = [resolve_symlinks(entry.root) for entry in resolved.roots_for(AccessMode.DENY)]
        if not denied:
            return "(allow file-read*)"
        filters, parents = [], {}
        for access_root in resolved.roots_for(AccessMode.READ):
            root = resolve_symlinks(access_root.root)
            carve_outs = [resolve_symlinks(path) for path in access_root.denied_subpaths]
            filters.append(_subtree(root, carve_outs, params))
            for hidden in denied:
                if root != hidden and is_within(root, hidden):
                    parents.update(dict.fromkeys((hidden, *parents_between(root, hidden))))
        rules = ["(allow file-read*\n" + "\n".join(filters) + "\n)"]
        rules += [f"(allow file-read-metadata (literal {params.add(path)}))" for path in parents]
        return "\n".join(rules)

    def _write_section(self, resolved: ResolvedFileSystem, params: _ParamTable) -> str:
        filters, pinned = [], {}
        for access_root in resolved.roots_for(AccessMode.WRITE):
            root = normalize_trusted_top_level_alias(access_root.root)
            carve_outs: dict[str, None] = {}
            for path in (
                *access_root.denied_subpaths,
                *access_root.read_only_subpaths,
                *(os.path.join(root, name) for name in access_root.protected_metadata_names),
            ):
                logical = normalize_trusted_top_level_alias(path)
                carve_outs.update(dict.fromkeys((logical, resolve_symlinks(logical))))
            filters.append(_subtree(root, carve_outs, params))
            pinned[root] = None
            for carve_out in carve_outs:
                pinned.update(dict.fromkeys(parents_between(carve_out, root)))
        if not filters:
            return ""
        return "\n".join(["(allow file-write*\n" + "\n".join(filters) + "\n)"] + _pins(pinned, params))


__all__ = ["SEATBELT_EXECUTABLE", "SeatbeltBackend"]
