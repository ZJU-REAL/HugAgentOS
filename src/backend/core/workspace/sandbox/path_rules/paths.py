"""The configured workspace root, session directory names and the user ids allowed in paths."""

from __future__ import annotations

import hashlib
import ntpath
import os
import posixpath
import re

_USER_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def safe_user_id(user_id: str | None) -> str:
    """The user id if valid, else an empty string."""
    return user_id if user_id and _USER_ID_RE.match(user_id) else ""


def session_root(root: str, session_id: str) -> str:
    value = (session_id or "").strip()
    if not value or len(value) > 512:
        raise ValueError("invalid workspace session_id")
    pathmod = ntpath if ntpath.splitdrive(root)[0] else posixpath
    return pathmod.join(root, ".sessions", hashlib.sha256(value.encode("utf-8")).hexdigest())


# Backend-side view of the sandbox workspace root and the only source for every ``/workspace``
# path we build or show to the model. Containers keep the default; the no-Docker local profile
# exports a real host dir once, so the backend and its runner child agree.
WORKSPACE = os.getenv("SCRIPT_RUNNER_WORKSPACE", "/workspace")

# Below the workspace root, owned by the local runner: interpreter shims and the
# script files of running commands. Confined commands may read it, not write it.
RUNTIME_DIRNAME = ".runtime"
