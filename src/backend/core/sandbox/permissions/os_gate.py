"""Desktop local mode → OS sandbox policy.

This is the one place that translates what the user chose into what the sandbox
enforces. Everything below it (:mod:`core.sandbox.oslayer`) is platform
mechanics; everything above it is product vocabulary — the permission preset in
the composer, the folders authorized in 设置 → 本地权限, and the per-category
danger dispositions.

The mapping, in full:

===========================  ==============================================
User's choice                Resulting policy
===========================  ==============================================
Preset ``full``              No confinement at all. This is the preset whose
                             entire meaning is "run it as me"; honouring it is
                             not a fallback, it is the setting.
Preset ``ask`` / ``auto``    Filesystem restricted: reads open **except** this
                             install's own directories (see
                             :func:`protected_read_paths`; the programs shipped
                             in them stay readable), writes limited to
                             the workspace, the folders granted read-write, and
                             the paths this one command was approved to write.
                             Scratch space is private.
Grant mode ``read``          Contributes a readable root and no write.
``workspace_write = block``  No writable roots at all — a read-only sandbox.
``danger.network = block``   Network restricted; anything else leaves it open,
                             because the command-level gate has already made
                             the call about this specific command.
``danger.system_write``      Unless set to ``allow``, protected system areas
                             never become writable roots, no matter which grant
                             or one-shot target asked for them.
===========================  ==============================================

There is no path through this module that produces "unconfined" without the user
having chosen it: an unavailable backend or an unenforceable policy raises out of
:func:`confine`, and the caller turns that into a refusal.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Sequence

from core.sandbox.oslayer import (
    NetworkPolicy,
    PolicyContext,
    SandboxLaunch,
    SandboxPolicy,
    SandboxUnavailableError,
    SandboxUnenforceableError,
    build_filesystem_policy,
    build_launch,
    get_platform_backend,
)
from core.sandbox.oslayer import unavailable_reason as confinement_unavailable_reason
from core.sandbox.oslayer.paths import is_within
from core.sandbox.workspace.paths import RUNTIME_DIRNAME, WORKSPACE

# Basenames that stay read-only inside every writable root. These are the files
# that describe a project's own authority rather than its content: rewriting the
# version-control metadata would let a command rewrite the record of what it
# did, and the agent's own state directory decides what the next run is allowed
# to do. Codex protects the same class of paths for the same reason.
VERSION_CONTROL_METADATA_NAME = ".git"


def local_state_dir() -> str:
    """Where the desktop install keeps its local state.

    Reuses the data directory the rest of local mode already agrees on rather
    than introducing a sandbox-specific location.
    """
    from core.config.runtime_env import local_data_dir

    return str(local_data_dir())


def protected_metadata_names() -> tuple[str, ...]:
    """Protected basenames for this install.

    The agent's own state directory is derived from where local mode actually
    put it, so a rebranded build protects its own directory name without anyone
    editing a list. Windows keeps that state in a directory called ``data``: a
    plain name like that also belongs to ordinary project folders and is not
    protected by name.
    """
    state_name = os.path.basename(local_state_dir())
    names = (VERSION_CONTROL_METADATA_NAME,)
    return (*names, state_name) if state_name.startswith(".") else names


def protected_read_paths() -> tuple[str, ...]:
    """Directories a sandboxed command may not read, derived from this install.

    These hold the agent's own authority and records — the local database, the
    desktop bridge secret, the capability store, the installed runtime. A
    command that could read them could read every past conversation and then
    authenticate to the local backend as the signed-in user.

    The locations come from what the desktop shell actually injected at startup,
    so a rebranded or relocated install protects its own directories with no
    list to maintain.

    Only the workspace lives inside them, and it stays reachable: the sandbox
    resolves the *narrowest* matching entry, and the writable workspace root is
    deeper than the data root denied here.
    """
    from core.config.runtime_env import CAPS_ROOT_ENV

    candidates = [local_state_dir()]
    caps_root = (os.getenv(CAPS_ROOT_ENV) or "").strip()
    if caps_root:
        candidates.append(str(Path(caps_root).expanduser()))
    return tuple(dict.fromkeys(candidates))


def capability_skill_roots() -> tuple[str, ...]:
    """Skill content inside the capability store, which commands may read but not write.

    The store as a whole stays in :func:`protected_read_paths`: beside the skills
    it holds ``mcp.json`` and plugin manifests, which can carry credentials. A
    skill's own files are instructions and scripts the agent is told to run, so
    exactly those directories are reopened read-only — installed skills, every
    plugin package's ``skills`` folder, the per-run views that link to them, and
    the area new skills are unpacked in.
    A directory that resolves outside the store is never opened.

    The views are opened as one directory. They hold nothing but links into the
    skills above, a store keeps hundreds of them, and Seatbelt compiles the
    profile for every command in time that grows with the square of its paths.
    """
    from core.config.runtime_env import CAPS_ROOT_ENV

    raw = (os.getenv(CAPS_ROOT_ENV) or "").strip()
    if not raw:
        return ()
    root = Path(raw).expanduser()
    try:
        resolved_root = root.resolve()
    except OSError:
        return ()
    candidates = [root / "skills", *sorted(root.glob("plugins/*/*/*/package/skills"))]
    # Skills are unpacked in staging and moved into place. Windows keeps a file's
    # label when it moves, so a closed staging area would publish unreadable skills.
    candidates += [root / ".capabilities" / name for name in ("views", "staging-skill")]
    roots = []
    for candidate in candidates:
        try:
            if candidate.is_dir() and candidate.resolve().is_relative_to(resolved_root):
                roots.append(str(candidate))
        except OSError:
            continue
    return tuple(roots)


def runtime_read_roots(denied_paths: Sequence[str]) -> tuple[str, ...]:
    """Installed programs inside a denied path that commands are meant to run.

    The bundled Python, Node, browser shell and Office tools, the built-in skill
    scripts, fonts and the site template all live in this install's own
    directories. Each component's directory is reopened, for reading; the desktop
    shell keeps every release it unpacked under one, which opens as a whole. The
    databases and credentials next to them stay hidden.
    """
    from extensions.paths import SKILLS_DIR

    candidates = [sys.prefix, sys.base_prefix, str(SKILLS_DIR)]
    for name in (
        "HUGAGENT_RELEASES_ROOT",
        "NODE_PATH",
        "PLAYWRIGHT_BROWSERS_PATH",
        "JX_FONT_DIR",
        "SITE_TEMPLATE_HOME",
    ):
        candidates += (os.getenv(name) or "").split(os.pathsep)
    node = shutil.which("node")
    if node:
        directory = Path(node).resolve().parent
        candidates.append(str(directory.parent if directory.name == "bin" else directory))

    denied = [os.path.realpath(path) for path in denied_paths]
    roots = []
    for candidate in filter(None, candidates):
        root = os.path.realpath(candidate)
        # Never a directory that itself holds a denied one.
        if any(is_within(root, path) for path in denied) and not any(
            is_within(path, root) for path in denied
        ):
            roots.append(root)
    return tuple(dict.fromkeys(roots))


def runner_owned_paths() -> tuple[str, ...]:
    """Directories in the shared workspace that later commands execute from.

    The runner's ``.runtime`` (command scripts, interpreter shims) and the skill
    views are on the path of every command, including ones the user lets run
    unconfined, so a confined command must not be able to rewrite them.
    """
    owned = [os.path.join(WORKSPACE, RUNTIME_DIRNAME)]
    skills = (os.getenv("SANDBOX_SKILLS_DIR") or "").strip()
    if skills:
        owned.append(skills)
    return tuple(owned)


def build_context() -> PolicyContext:
    """Executor facts the policy is resolved against."""
    return PolicyContext(
        temp_dirs=(tempfile.gettempdir(),),
        protected_metadata_names=protected_metadata_names(),
        state_dir=local_state_dir(),
        local_sockets=_local_sockets(),
    )


def _local_sockets() -> tuple[str, ...]:
    """The desktop shell's render socket: skill scripts render through it (desktop/scripts/render-relay.py)."""
    path = os.getenv("HUGAGENT_RENDER_SOCKET", "")
    return (os.path.realpath(path),) if path and os.path.exists(path) else ()


@dataclass(frozen=True)
class LocalAccessDecision:
    """What the permission layer decided this command may touch.

    ``writable_roots`` are already filtered by the permission layer's own rules
    (system areas, out-of-scope targets); this module does not second-guess
    them, it only expresses them.
    """

    approval_mode: str
    unconfined: bool = False
    writable_roots: tuple[str, ...] = ()
    readable_roots: tuple[str, ...] = ()
    denied_paths: tuple[str, ...] = ()
    network_allowed: bool = True
    writable_scratch: bool = True


def build_policy(decision: LocalAccessDecision) -> SandboxPolicy:
    """Turn a permission decision that asks for confinement into a sandbox policy."""
    readable_roots = (
        *decision.readable_roots,
        *runtime_read_roots(decision.denied_paths),
        *runner_owned_paths(),
    )
    return SandboxPolicy(
        filesystem=build_filesystem_policy(
            writable_roots=decision.writable_roots,
            readable_roots=readable_roots,
            denied_paths=decision.denied_paths,
            writable_temp=decision.writable_scratch,
        ),
        network=NetworkPolicy.ENABLED if decision.network_allowed else NetworkPolicy.RESTRICTED,
    )


def confine(policy: SandboxPolicy, context: PolicyContext) -> SandboxLaunch:
    """Build the confined launch, or raise saying exactly why it cannot."""
    return build_launch(policy, context)


def backend_name(platform: Optional[str] = None) -> str:
    """Human-facing name of the platform's confinement mechanism."""
    backend = get_platform_backend(platform)
    return backend.name if backend is not None else ""


__all__ = [
    "LocalAccessDecision",
    "SandboxUnavailableError",
    "SandboxUnenforceableError",
    "VERSION_CONTROL_METADATA_NAME",
    "backend_name",
    "build_context",
    "build_policy",
    "confine",
    "confinement_unavailable_reason",
    "local_state_dir",
    "protected_metadata_names",
    "protected_read_paths",
]
