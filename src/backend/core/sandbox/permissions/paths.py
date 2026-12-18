"""Path identity and containment checks used by the local command classifier."""

from __future__ import annotations

import ntpath
import os
import posixpath
import re


def _pathmod(platform: str):
    return ntpath if platform == "windows" else posixpath


def _norm(path: str, platform: str) -> str:
    pm = _pathmod(platform)
    norm = pm.normpath(path)
    if platform == "windows":
        norm = norm.replace("/", "\\").casefold()
    return norm.rstrip(pm.sep) or pm.sep


def _canonical(path: str, platform: str) -> str:
    """Resolve path identity before doing containment checks.

    On the current host this resolves symlinks (including an existing symlink
    parent of a not-yet-created file). Cross-platform unit-test inputs retain
    their native lexical semantics instead of being interpreted by the host OS.
    """
    expanded = os.path.expanduser(path)
    actual_windows = os.name == "nt"
    if (platform == "windows") == actual_windows:
        expanded = os.path.realpath(os.path.abspath(expanded))
    return _norm(expanded, platform)


def _is_under(path: str, base: str, platform: str) -> bool:
    """True when ``path`` equals ``base`` or is nested inside it."""
    pm = _pathmod(platform)
    p = _norm(path, platform)
    b = _norm(base, platform)
    if platform != "windows" and b == pm.sep:
        return p.startswith(pm.sep)
    return p == b or p.startswith(b + pm.sep)


def _looks_like_path(token: str, platform: str) -> bool:
    if not token or token.startswith("-"):
        return False
    # URLs are command arguments, not host paths.  Treating them as relative
    # paths produces misleading scope decisions for curl/wget.
    if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", token):
        return False
    if token.startswith("~") or "/" in token:
        return True
    if platform == "windows":
        # backslash path or drive-letter absolute
        return "\\" in token or bool(re.match(r"^[A-Za-z]:", token))
    return False


def _resolve(token: str, cwd: str, platform: str) -> str:
    pm = _pathmod(platform)
    t = token
    if t.startswith("~"):
        return _canonical(t, platform)
    if pm.isabs(t):
        return _canonical(t, platform)
    return _canonical(pm.join(cwd, t), platform)


def _system_write_roots(platform: str) -> tuple[str, ...]:
    return (
        (r"C:\Windows", r"C:\Program Files", r"C:\Program Files (x86)")
        if platform == "windows"
        else (
            "/etc",
            "/usr",
            "/bin",
            "/sbin",
            "/boot",
            "/sys",
            "/lib",
            "/lib64",
            "/System",
            "/Library",
        )
    )


def _is_system_write_path(path: str, platform: str) -> bool:
    roots = _system_write_roots(platform)
    return any(_is_under(path, root, platform) for root in roots)


def intersects_system_write_area(path: str, platform: str = "posix") -> bool:
    """Whether a writable root overlaps a protected system directory."""
    resolved = _canonical(path, platform)
    return any(
        _is_under(resolved, root, platform) or _is_under(root, resolved, platform)
        for root in _system_write_roots(platform)
    )
