"""macOS backend: Apple Seatbelt, closed by default.

The profile starts at ``(deny default)`` and every capability the command gets
is written out explicitly — reads, writes, network, Mach services, sysctls. The
baseline lives in :mod:`profiles` as verbatim Seatbelt policy files; this module
only generates the *dynamic* part: the roots the policy grants, the carve-outs
inside them, and the network section.

Ported from Codex's ``codex-rs/sandboxing/src/seatbelt.rs`` (Apache-2.0). Two
details from that implementation are load-bearing and easy to lose:

* Every path is passed as a ``-D`` parameter and referenced as
  ``(param "NAME")``, never interpolated into the profile text, so a directory
  whose name contains a quote cannot alter the policy.
* A writable root is normalized *without* resolving its own symlinks. Resolving
  them would grant the link's target, and the link is something the sandboxed
  command itself may be able to rewrite.

Worth knowing about scratch space: Seatbelt can only grant paths, it cannot
substitute private storage the way a mount namespace can. So an ephemeral write
root here means the platform's temp directories really are writable — the
per-user one macOS hands out, and ``/tmp``. That is what Codex grants too, and
it is the honest limit of this backend rather than an oversight; Linux and
Windows give the command private scratch because their mechanisms allow it.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Iterable

from core.sandbox.oslayer.models import (
    AccessMode,
    NetworkPolicy,
    PolicyContext,
    ResolvedFileSystem,
    SandboxPolicy,
)
from core.sandbox.oslayer.paths import (
    filesystem_root,
    is_within,
    normalize_trusted_top_level_alias,
    parents_between,
    resolve_symlinks,
)

from .backend import SandboxBackend, SandboxLaunch

# Only ever the system binary: an attacker who can put a different
# ``sandbox-exec`` earlier on PATH would otherwise choose the sandbox. If this
# path itself has been tampered with, the machine is already lost.
SEATBELT_EXECUTABLE = "/usr/bin/sandbox-exec"

_PROFILE_DIR = Path(__file__).resolve().parent / "profiles"


@lru_cache(maxsize=None)
def _profile(name: str) -> str:
    return (_PROFILE_DIR / f"{name}.sbpl").read_text(encoding="utf-8")


class _ParamTable:
    """Accumulates ``-D`` definitions and hands back their ``(param ...)`` terms."""

    def __init__(self) -> None:
        self._names: dict[str, str] = {}

    def add(self, value: str) -> str:
        name = self._names.setdefault(value, f"PATH_{len(self._names)}")
        return f'(param "{name}")'

    @property
    def definitions(self) -> tuple[str, ...]:
        return tuple(f"-D{name}={value}" for value, name in self._names.items())


def _subtree(root: str, carve_outs: Iterable[str], params: _ParamTable) -> str:
    """Filter matching ``root`` and everything below it except ``carve_outs``.

    This is how a narrower rule closes part of a broader one without rule
    ordering mattering. The exact carve-out is excluded as well as everything
    beneath it: ``subpath`` alone still permits first-time creation of the path
    itself.
    """
    parts = [f"(subpath {params.add(root)})"]
    for carve_out in carve_outs:
        param = params.add(carve_out)
        parts.append(f"(require-not (literal {param}))")
        parts.append(f"(require-not (subpath {param}))")
    return parts[0] if len(parts) == 1 else "(require-all " + " ".join(parts) + ")"


def _pins(paths: Iterable[str], params: _ParamTable) -> list[str]:
    """Keep ``paths`` where they are: a later rule wins, so these beat the write grants."""
    return [f"(deny file-write-unlink (literal {params.add(path)}))" for path in paths]


def _network_section(network: NetworkPolicy) -> str:
    """Network rules, or nothing at all.

    With ``(deny default)`` at the top of the profile, emitting nothing *is* the
    restriction — there is no separate deny to write.
    """
    if not network.is_enabled:
        return ""
    return "(allow network-outbound)\n(allow network-inbound)\n" + _profile("network")


def _socket_section(sockets: tuple[str, ...], params: _ParamTable) -> str:
    """Connections to named local sockets, allowed whatever the network policy.

    The socket itself stays out of reach for writing: it lives in the shared temp
    directory, and a command that could swap it would be answering the next one.
    """
    rules: list[str] = []
    for path in sockets:
        param = params.add(path)
        rules.append(f"(allow network-outbound (remote unix-socket (path-literal {param})))")
        rules.append(f"(deny file-write* (literal {param}))")
        rules += _pins(parents_between(path, filesystem_root()), params)
    return "\n".join(rules)


class SeatbeltBackend(SandboxBackend):
    """Confines a command with ``sandbox-exec`` and a generated profile."""

    name = "seatbelt"

    def unavailable_reason(self) -> str:
        if not os.path.exists(SEATBELT_EXECUTABLE):
            return f"本机缺少 macOS 沙箱运行器 {SEATBELT_EXECUTABLE}"
        return ""

    def _build_launch(
        self,
        resolved: ResolvedFileSystem,
        policy: SandboxPolicy,
        context: PolicyContext,
    ) -> SandboxLaunch:
        params = _ParamTable()
        sections = [_profile("base")]

        sections.append(self._read_section(resolved, params))
        sections.append(self._write_section(resolved, params))
        sections.append(_network_section(policy.network))
        sections.append(_socket_section(context.local_sockets, params))
        sections.append(_profile("preferences"))

        profile_text = "\n".join(section for section in sections if section)
        argv = (SEATBELT_EXECUTABLE, "-p", profile_text, *params.definitions, "--")
        return SandboxLaunch(backend=self.name, argv_prefix=argv)

    def _read_section(self, resolved: ResolvedFileSystem, params: _ParamTable) -> str:
        denied = [resolve_symlinks(entry.root) for entry in resolved.roots_for(AccessMode.DENY)]
        if not denied:
            return "(allow file-read*)"
        # Every readable root with its own carve-outs, already resolved
        # narrowest-wins: a root granted inside a denied one (the workspace in
        # the install's data directory) reopens reads there, since Seatbelt's
        # file-write* alone would not let a command read its own script.
        filters: list[str] = []
        parents: dict[str, None] = {}
        for access_root in resolved.roots_for(AccessMode.READ):
            root = resolve_symlinks(access_root.root)
            carve_outs = [resolve_symlinks(path) for path in access_root.denied_subpaths]
            filters.append(_subtree(root, carve_outs, params))
            for hidden in denied:
                if root != hidden and is_within(root, hidden):
                    parents.update(dict.fromkeys((hidden, *parents_between(root, hidden))))
        rules = ["(allow file-read*\n" + "\n".join(filters) + "\n)"]
        # node, git and realpath() stat every directory above the file they open.
        # Their names are already in the command's own path; listing and reading
        # them stays closed.
        rules += [f"(allow file-read-metadata (literal {params.add(path)}))" for path in parents]
        return "\n".join(rules)

    def _write_section(self, resolved: ResolvedFileSystem, params: _ParamTable) -> str:
        filters: list[str] = []
        pinned: dict[str, None] = {}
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
            # Rules match paths, so moving the root, or a directory between it and
            # a carve-out, would carry the protected files out from under them.
            pinned[root] = None
            for carve_out in carve_outs:
                pinned.update(dict.fromkeys(parents_between(carve_out, root)))
        if not filters:
            return ""
        rules = ["(allow file-write*\n" + "\n".join(filters) + "\n)"]
        return "\n".join(rules + _pins(pinned, params))


__all__ = ["SEATBELT_EXECUTABLE", "SeatbeltBackend"]
