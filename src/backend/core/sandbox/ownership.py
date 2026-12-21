"""Who owns what inside an OpenSandbox sandbox: the one place that decides it.

User code runs as the sandbox user (ubuntu, uid 1000), the same uid as the backend's
appuser, so files on shared host mounts belong to both sides. Everything else that
touches a sandbox runs as root: execd's file API, setup and reset commands, Docker
creating mount points, and snapshots that keep whatever older code left behind. A
directory root leaves in the user's area makes the next user command fail with EACCES.

So nothing outside this module chowns, picks a uid or creates the layout. Ownership is
settled whenever a sandbox is handed to a session (``prepare_command``: created,
restored from a snapshot, attached, or reset for reuse). Under ``/workspace`` and the
sandbox user's HOME, everything outside mounts and the layout's root-kept and fenced
directories belongs to the sandbox user. Root writes in between claim their own paths
(``claim_command``). User commands get their identity from ``as_user``, file-space
copies from ``space_owner`` and object mounts from ``mount_owner_options``.
"""

from __future__ import annotations

import json
import shlex
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Optional

from core.sandbox.constants import SANDBOX_HOME
from core.sandbox.workspace.paths import WORKSPACE

# The sandbox user. Matches the backend container's appuser and the image's ubuntu
# account (docker/sandbox/Dockerfile.opensandbox).
_UID = 1000
_GID = 1000
# Interpreter of the OpenSandbox image; -I -S keeps startup to the standard library.
_PYTHON = "/opt/python/current/bin/python3"
# HOME directories the sandbox user needs before anything runs; the image creates the
# same ones (Dockerfile.opensandbox) and a reset recreates them.
_HOME_DIRS = (".cache", ".config", ".jupyter", ".local", ".npm")

# Runs as root inside the sandbox. Creates the layout, then gives every root-owned entry
# under the user roots to the sandbox user, without entering mounts or the root-kept and
# fenced directories. Layout failures exit non-zero so the caller retries; an entry that
# cannot be fixed is only reported. Prints what it did as JSON.
_PREPARE = r"""
import json, os, stat, sys, time
began = time.monotonic()
spec = json.loads(sys.argv[1])
user = (spec["uid"], spec["gid"])
mounts = {line.split()[4].encode().decode("unicode_escape") for line in open("/proc/self/mountinfo")}
skip = mounts | set(spec["root_dirs"]) | set(spec["fenced"])
fixed, scanned, errors = 0, 0, []

def own(path, owner):
    global fixed
    info = os.lstat(path)
    if (info.st_uid, info.st_gid) != owner:
        os.lchown(path, *owner)
        fixed += 1

for path in spec["root_dirs"]:
    if path not in mounts:
        if not os.path.lexists(path):
            os.mkdir(path, 0o755)
        own(path, (0, 0))
for path in spec["user_dirs"]:
    if path not in mounts:
        os.makedirs(path, exist_ok=True)
        own(path, user)

stack = []
for root in spec["roots"]:
    if os.path.isdir(root) and not os.path.islink(root):
        if root not in mounts and os.lstat(root).st_uid == 0:
            own(root, user)
        stack.append(root)
while stack:
    base = stack.pop()
    try:
        entries = list(os.scandir(base))
    except OSError as exc:
        errors.append(base + ": " + exc.strerror)
        continue
    for entry in entries:
        if entry.path in skip:
            continue
        try:
            info = entry.stat(follow_symlinks=False)
            scanned += 1
            if info.st_uid == 0:
                os.lchown(entry.path, *user)
                fixed += 1
            if stat.S_ISDIR(info.st_mode):
                stack.append(entry.path)
        except OSError as exc:
            errors.append(entry.path + ": " + exc.strerror)

for link, target in spec["links"]:
    if os.path.islink(link):
        if os.readlink(link) == target:
            continue
        os.unlink(link)
    elif os.path.lexists(link):
        continue
    os.symlink(target, link)

print(json.dumps({"fixed": fixed, "scanned": scanned, "errors": len(errors),
                  "first_errors": errors[:3], "ms": round((time.monotonic() - began) * 1000, 1)}))
"""


@dataclass(frozen=True)
class WorkspaceLayout:
    """The directory conventions of one sandbox session.

    ``root_dirs`` stay root:root so a stray write fails loudly; what is inside them is
    filled by their owners (file spaces). ``fenced`` directories hold state other code
    owns and are never touched. ``user_dirs`` are created for the sandbox user.
    ``links`` are (link, target) pairs, replaced only while the link is a symlink or missing.
    """

    root_dirs: tuple[str, ...] = ()
    fenced: tuple[str, ...] = ()
    user_dirs: tuple[str, ...] = ()
    links: tuple[tuple[str, str], ...] = ()

    def extend(self, *, root_dirs=(), fenced=(), user_dirs=(), links=()) -> "WorkspaceLayout":
        return WorkspaceLayout(
            self.root_dirs + tuple(root_dirs),
            self.fenced + tuple(fenced),
            self.user_dirs + tuple(user_dirs),
            self.links + tuple(links),
        )


def workspace_layout(user_slug: str = "") -> WorkspaceLayout:
    """The layout every OpenSandbox session has; ``user_slug`` adds the account's /myspace."""
    from core.capabilities.constants import SKILL_MOUNT_ROOT

    layout = WorkspaceLayout(
        root_dirs=(f"{WORKSPACE}/myspace",),
        fenced=(SKILL_MOUNT_ROOT,),
        user_dirs=(f"{WORKSPACE}/scratch", *(f"{SANDBOX_HOME}/{name}" for name in _HOME_DIRS)),
    )
    if user_slug:
        personal = f"{WORKSPACE}/myspace/{user_slug}"
        layout = layout.extend(user_dirs=(personal,), links=(("/myspace", personal),))
    return layout


def prepare_command(layout: WorkspaceLayout) -> str:
    """Shell command, run as root, that brings a sandbox to ``layout`` and fixes ownership."""
    spec = {
        "uid": _UID,
        "gid": _GID,
        "roots": [WORKSPACE, SANDBOX_HOME],
        "root_dirs": list(layout.root_dirs),
        "fenced": list(layout.fenced),
        "user_dirs": list(layout.user_dirs),
        "links": [list(pair) for pair in layout.links],
    }
    return shlex.join([_PYTHON, "-I", "-S", "-c", _PREPARE, json.dumps(spec)])


def prepare_report(stdout: str) -> dict:
    """What ``prepare_command`` printed; empty when it printed nothing readable."""
    for line in reversed(stdout.strip().splitlines()):
        try:
            report = json.loads(line)
        except ValueError:
            continue
        if isinstance(report, dict):
            return report
    return {}


def claim_command(path: str, layout: WorkspaceLayout) -> Optional[str]:
    """Command that gives a path root just wrote, and the directories created for it, to the user.

    Walks up from ``path`` until ``/workspace`` or a root-kept directory, which keep
    their owner. Paths outside ``/workspace`` or inside fenced directories are not claimed.
    """
    target = PurePosixPath(path)
    prefix = WORKSPACE.rstrip("/") + "/"
    if not target.as_posix().startswith(prefix):
        return None
    if any(target.as_posix() == d or target.as_posix().startswith(d + "/") for d in layout.fenced):
        return None
    stop = set(layout.root_dirs)
    targets = []
    while target.as_posix().startswith(prefix) and target.as_posix() not in stop:
        targets.append(shlex.quote(target.as_posix()))
        target = target.parent
    if not targets:
        return None
    return f"chown -h {_UID}:{_GID} -- {' '.join(targets)}"


def as_user(**options: Any):
    """``RunCommandOpts`` that run a command as the sandbox user."""
    from opensandbox.models.execd import RunCommandOpts

    return RunCommandOpts(uid=_UID, gid=_GID, **options)


def sandbox_user() -> tuple[int, int]:
    """(uid, gid) of the sandbox user, for code that must recognize its processes."""
    return _UID, _GID


def space_owner(writable: bool) -> tuple[int, int]:
    """Owner of a synchronized file-space copy: the user may write only writable spaces."""
    return (_UID, _GID) if writable else (0, 0)


def mount_owner_options() -> list[str]:
    """FUSE options that present an object mount as owned by the sandbox user."""
    return [f"uid={_UID}", f"gid={_GID}"]
