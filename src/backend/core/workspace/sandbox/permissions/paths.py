"""Path identity and containment checks used by the local command classifier."""

from __future__ import annotations

import functools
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


def real_path(path: str) -> str:
    """The file ``path`` names on this host, whichever links it goes through."""
    return os.path.realpath(os.path.abspath(os.path.expanduser(path)))


def canonical(path: str, platform: str) -> str:
    """Path identity for containment checks.

    On the current host this resolves symlinks, also in the parents of a file that does not
    exist yet. Paths of another platform (unit tests) stay lexical.
    """
    on_this_host = (platform == "windows") == (os.name == "nt")
    return _norm(real_path(path) if on_this_host else os.path.expanduser(path), platform)


def is_under(path: str, base: str, platform: str) -> bool:
    """True when ``path`` equals ``base`` or is nested inside it."""
    pm = _pathmod(platform)
    p = _norm(path, platform)
    b = _norm(base, platform)
    if platform != "windows" and b == pm.sep:
        return p.startswith(pm.sep)
    return p == b or p.startswith(b + pm.sep)


def looks_like_path(token: str, platform: str) -> bool:
    """Whether a command argument is spelled like a file path."""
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


def resolve(token: str, cwd: str, platform: str) -> str:
    """The path a command run in ``cwd`` means by ``token``."""
    pm = _pathmod(platform)
    if token.startswith("~") or pm.isabs(token):
        return canonical(token, platform)
    return canonical(pm.join(cwd, token), platform)


@functools.lru_cache(maxsize=None)
def _system_write_roots(platform: str) -> tuple[str, ...]:
    """Protected directories, each also under its resolved name.

    Callers compare paths that :func:`canonical` has resolved. macOS links ``/etc`` to
    ``/private/etc``, so the literal name alone would never match there.
    """
    literal = (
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
    return tuple(dict.fromkeys((*literal, *(canonical(root, platform) for root in literal))))


def is_system_write_path(path: str, platform: str) -> bool:
    """Whether ``path`` lies in a directory the operating system owns."""
    return any(is_under(path, root, platform) for root in _system_write_roots(platform))


def intersects_system_write_area(path: str, platform: str = "posix") -> bool:
    """Whether a writable root overlaps a protected system directory."""
    resolved = canonical(path, platform)
    return any(
        is_under(resolved, root, platform) or is_under(root, resolved, platform)
        for root in _system_write_roots(platform)
    )
