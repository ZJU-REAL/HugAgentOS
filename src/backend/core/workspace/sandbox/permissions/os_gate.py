"""Desktop local mode to OS sandbox policy translation."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Sequence

from core.foundation.config.constants import CAPS_ROOT_ENV
from core.foundation.config.data_dir import local_data_dir
from core.workspace.sandbox.oslayer import (
    NetworkPolicy,
    PolicyContext,
    SandboxLaunch,
    SandboxPolicy,
    SandboxUnavailableError,
    SandboxUnenforceableError,
    build_filesystem_policy,
    build_launch,
    get_platform_backend,
    unavailable_reason as confinement_unavailable_reason,
)
from core.workspace.sandbox.oslayer.paths import is_within
from core.workspace.sandbox.path_rules.paths import RUNTIME_DIRNAME, WORKSPACE

VERSION_CONTROL_METADATA_NAME = ".git"


def local_state_dir() -> str:
    return str(local_data_dir())


def protected_metadata_names() -> tuple[str, ...]:
    state_name = os.path.basename(local_state_dir())
    names = (VERSION_CONTROL_METADATA_NAME,)
    return (*names, state_name) if state_name.startswith(".") else names


def protected_read_paths() -> tuple[str, ...]:
    caps_root = _caps_root()
    candidates = [local_state_dir(), *([str(caps_root)] if caps_root else ())]
    return tuple(dict.fromkeys(candidates))


def _caps_root() -> Optional[Path]:
    raw = (os.getenv(CAPS_ROOT_ENV) or "").strip()
    return Path(raw).expanduser() if raw else None


def capability_skill_roots() -> tuple[str, ...]:
    """Read-only skill content directories inside the protected capability store."""
    root = _caps_root()
    if root is None:
        return ()
    try:
        resolved_root = root.resolve()
    except OSError:
        return ()
    candidates = [
        root / "skills",
        *sorted(root.glob("plugins/*/*/*/package/skills")),
        *(root / ".capabilities" / name for name in ("views", "staging-skill")),
    ]
    roots = []
    for candidate in candidates:
        try:
            if candidate.is_dir() and candidate.resolve().is_relative_to(resolved_root):
                roots.append(str(candidate))
        except OSError:
            continue
    return tuple(roots)


def runtime_read_roots(denied_paths: Sequence[str]) -> tuple[str, ...]:
    """Reopen bundled executable/runtime directories located inside denied paths."""
    from extensions.paths import SKILLS_DIR

    candidates = [sys.prefix, sys.base_prefix, str(SKILLS_DIR)]
    for name in ("HUGAGENT_RELEASES_ROOT", "NODE_PATH", "PLAYWRIGHT_BROWSERS_PATH", "JX_FONT_DIR", "SITE_TEMPLATE_HOME"):
        candidates += (os.getenv(name) or "").split(os.pathsep)
    node = shutil.which("node")
    if node:
        directory = Path(node).resolve().parent
        candidates.append(str(directory.parent if directory.name == "bin" else directory))

    denied = [os.path.realpath(path) for path in denied_paths]
    roots = []
    for candidate in filter(None, candidates):
        root = os.path.realpath(candidate)
        if any(is_within(root, path) for path in denied) and not any(is_within(path, root) for path in denied):
            roots.append(root)
    return tuple(dict.fromkeys(roots))


def runner_owned_paths() -> tuple[str, ...]:
    owned = [os.path.join(WORKSPACE, RUNTIME_DIRNAME)]
    skills = (os.getenv("SANDBOX_SKILLS_DIR") or "").strip()
    if skills:
        owned.append(skills)
    return tuple(owned)


def build_context() -> PolicyContext:
    return PolicyContext(
        temp_dirs=(tempfile.gettempdir(),),
        protected_metadata_names=protected_metadata_names(),
        state_dir=local_state_dir(),
        local_sockets=_local_sockets(),
    )


def _local_sockets() -> tuple[str, ...]:
    path = os.getenv("HUGAGENT_RENDER_SOCKET", "")
    return (os.path.realpath(path),) if path and os.path.exists(path) else ()


@dataclass(frozen=True)
class LocalAccessDecision:
    approval_mode: str
    unconfined: bool = False
    writable_roots: tuple[str, ...] = ()
    readable_roots: tuple[str, ...] = ()
    denied_paths: tuple[str, ...] = ()
    network_allowed: bool = True
    writable_scratch: bool = True


def build_policy(decision: LocalAccessDecision) -> SandboxPolicy:
    readable_roots = (*decision.readable_roots, *runtime_read_roots(decision.denied_paths), *runner_owned_paths())
    return SandboxPolicy(
        filesystem=build_filesystem_policy(
            writable_roots=decision.writable_roots, readable_roots=readable_roots,
            denied_paths=decision.denied_paths, writable_temp=decision.writable_scratch,
        ),
        network=NetworkPolicy.ENABLED if decision.network_allowed else NetworkPolicy.RESTRICTED,
    )


def confine(policy: SandboxPolicy, context: PolicyContext) -> SandboxLaunch:
    return build_launch(policy, context)


def backend_name(platform: Optional[str] = None) -> str:
    backend = get_platform_backend(platform)
    return backend.name if backend is not None else ""


__all__ = [
    "LocalAccessDecision", "SandboxUnavailableError", "SandboxUnenforceableError",
    "VERSION_CONTROL_METADATA_NAME", "backend_name", "build_context", "build_policy",
    "confine", "confinement_unavailable_reason", "local_state_dir",
    "protected_metadata_names", "protected_read_paths",
]
