"""Files for Personal Agent."""
import hashlib
import os
import posixpath
import stat
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from core.foundation.config.personal_agent_settings import personal_agent_settings
from personal_agent.memory import layout
from personal_agent.constants import (
    CONTEXT_FILES, DREAMS_FILE, EDIT_MAX_BYTES, FILE_ROLES, HEARTBEAT_FILE, JOURNAL_DIR, MEMORY_SCHEMA_FILE,
    READ_MAX_BYTES, TASK_UID, TREE_LIMIT_MAX, TREE_MAX_ENTRIES, WORKSPACE,
)

class WorkspaceUnavailable(RuntimeError):
    """The permanent workspace volume is not configured on this backend."""

def local_workspace(ident):
    settings = personal_agent_settings()
    root = (settings.local_volume_root or "").strip() or settings.volume_root
    if not root or not Path(root).is_absolute():
        raise WorkspaceUnavailable("Personal workspace volume is not configured")
    return Path(root) / ident / "workspace"

def create_workspace(ident):
    """The workspace root, created when it is not there yet."""
    root = local_workspace(ident)
    root.mkdir(parents=True, exist_ok=True)
    try: os.chmod(root, 0o700)
    except OSError: pass
    return root

def relative(path):
    """A normalized workspace-relative path. Accepts "/workspace/x" or "x"."""
    if not isinstance(path, str) or "\x00" in path: raise ValueError("Invalid path")
    path = path.strip()
    if path in ("", WORKSPACE, WORKSPACE + "/", "/", "."): return ""
    if path.startswith(WORKSPACE + "/"): path = path[len(WORKSPACE) + 1:]
    if path.startswith("/"): raise ValueError("Path must be inside /workspace")
    path = posixpath.normpath(path)
    if path == ".": return ""
    if path.startswith("..") or "/../" in "/" + path + "/": raise ValueError("Path must be inside /workspace")
    return path

def editable(rel):
    """What the owner may edit in the workspace editor. Memory files among them are saved
    through personal_agent.memory.store; memory/_schema.md and journal/ are platform-written."""
    if rel in CONTEXT_FILES or rel == HEARTBEAT_FILE: return True
    return layout.is_wiki(rel) and rel != MEMORY_SCHEMA_FILE

def _writable(rel):
    """What _write_file may replace: editable files and the wiki's own files (seeded by the platform)."""
    return editable(rel) or layout.is_wiki(rel)

def _tail(rel):
    """The journal and the Dreaming report grow at the end: read their latest part."""
    return rel.split("/")[0] == JOURNAL_DIR or rel == DREAMS_FILE

def _open_dir(root, parts, create=False):
    """Walk directories without following links; returns an fd for the last one."""
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in parts:
            if create:
                try: os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError: pass
                else: _own(part, fd)
            new = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = new
        return fd
    except BaseException:
        os.close(fd)
        raise

def _own(name, dir_fd):
    # The task user owns the workspace. A non-root backend keeps its own ownership.
    try: os.chown(name, TASK_UID, TASK_UID, dir_fd=dir_fd, follow_symlinks=False)
    except (PermissionError, NotImplementedError, OSError): pass

def _read(root, rel, limit, *, tail=False):
    parts = rel.split("/")
    dfd = _open_dir(root, parts[:-1])
    try:
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
    finally:
        os.close(dfd)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode): raise IsADirectoryError(rel)
        if tail and info.st_size > limit: handle.seek(info.st_size - limit)
        return handle.read(limit + 1), info

def read_text(ident, rel):
    """The file's text, or None when it does not exist, is a link or is not a regular file."""
    try:
        data, _ = _read(local_workspace(ident), rel, READ_MAX_BYTES, tail=_tail(rel))
    except (FileNotFoundError, NotADirectoryError, IsADirectoryError, OSError):
        return None
    return data[:READ_MAX_BYTES].decode("utf-8", errors="replace")

def etag(data):
    return hashlib.sha256(data).hexdigest()[:32]

def read_file(ident, path):
    rel = relative(path)
    if not rel: raise IsADirectoryError("Path is a directory")
    root = local_workspace(ident)
    try:
        data, info = _read(root, rel, READ_MAX_BYTES, tail=_tail(rel))
    except FileNotFoundError:
        raise LookupError("File not found") from None
    except OSError as exc:
        # ELOOP: the final component is a link. The backend never follows one.
        raise PermissionError("File cannot be opened") from exc
    truncated = info.st_size > READ_MAX_BYTES
    data = data[:READ_MAX_BYTES]
    binary = b"\x00" in data[:8192]
    text = None
    if not binary:
        try: text = data.decode("utf-8")
        except UnicodeDecodeError:
            if truncated: text = data.decode("utf-8", errors="ignore")
            else: binary = True
    return {"path": WORKSPACE + "/" + rel, "size": info.st_size, "modified": info.st_mtime,
            "binary": binary, "truncated": truncated, "content": ("[Earlier records omitted; showing the latest records.]\n" + text if truncated and _tail(rel) and text is not None else text), "etag": etag(data),
            "editable": editable(rel) and not binary and info.st_size <= EDIT_MAX_BYTES, "role": FILE_ROLES.get(rel)}

LOCK_WAIT_SECONDS = 5
_held = threading.local()


@contextmanager
def workspace_lock(ident, wait=None):
    """Serialize memory writes, editor saves and Dreaming across processes (flock on the workspace).

    Re-entrant within a thread. Waits up to `wait` seconds, then raises BlockingIOError,
    which memory.store reports as a 409."""
    import fcntl
    held = _held.__dict__.setdefault("idents", {})
    if held.get(ident):
        held[ident] += 1
        try: yield
        finally: held[ident] -= 1
        return
    fd = _open_dir(local_workspace(ident), [])
    try:
        deadline = time.monotonic() + (LOCK_WAIT_SECONDS if wait is None else wait)
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline: raise
                time.sleep(0.05)
        held[ident] = 1
        try: yield
        finally: held.pop(ident, None)
    finally:
        os.close(fd)

def write_file(ident, path, content, expected=None):
    """Replace one persona file atomically. expected is the etag the editor started from.
    Memory files (USER.md, MEMORY.md, memory/) go through personal_agent.memory.store."""
    if layout.is_memory(relative(path)): raise PermissionError("Memory files are written through the memory store")
    with workspace_lock(ident):
        return _write_file(ident, path, content, expected)

def _write_file(ident, path, content, expected=None):
    rel = relative(path)
    if not _writable(rel): raise PermissionError("Only workspace persona and memory files can be edited")
    data = content.encode("utf-8")
    if len(data) > EDIT_MAX_BYTES: raise ValueError("File exceeds 256 KiB")
    root = local_workspace(ident)
    if not root.exists(): raise LookupError("Workspace not created yet")
    parts = rel.split("/")
    dfd = _open_dir(root, parts[:-1], create=True)
    try:
        try:
            fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
            with os.fdopen(fd, "rb") as handle:
                info = os.fstat(handle.fileno())
                if not stat.S_ISREG(info.st_mode): raise ValueError("Memory is not a regular file")
                if info.st_size > EDIT_MAX_BYTES: raise ValueError("Files over 256 KiB cannot be replaced")
                current = etag(handle.read(READ_MAX_BYTES))
        except FileNotFoundError:
            current = None
        if expected is not None and expected != (current or ""):
            raise ValueError("File changed since it was opened")
        temporary = "." + parts[-1] + "." + os.urandom(6).hex() + ".tmp"
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dfd)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            _own(temporary, dfd)
            os.replace(temporary, parts[-1], src_dir_fd=dfd, dst_dir_fd=dfd)
            os.fsync(dfd)
        except BaseException:
            try: os.unlink(temporary, dir_fd=dfd)
            except OSError: pass
            raise
    finally:
        os.close(dfd)
    return read_file(ident, rel)

def tree(ident, limit=TREE_MAX_ENTRIES):
    """List the workspace breadth-first, so shallow entries come before deep ones when the listing is cut.

    Links are not followed, so the entry limit alone bounds the walk; truncated means a larger limit lists more.
    """
    root = local_workspace(ident)
    if not root.exists():
        return {"root": WORKSPACE, "exists": False, "entries": [], "truncated": False}
    limit = max(1, min(limit, TREE_LIMIT_MAX))
    entries, truncated, queue = [], False, [[]]
    while queue and not truncated:
        parts = queue.pop(0)
        try: fd = _open_dir(root, parts)
        except OSError: continue
        try:
            with os.scandir(fd) as items:
                children = sorted(items, key=lambda item: (not item.is_dir(follow_symlinks=False), item.name.lower()))
            for item in children:
                if item.name.startswith(".") and item.name.endswith(".tmp"): continue
                if len(entries) >= limit:
                    truncated = True
                    break
                rel = "/".join([*parts, item.name])
                info = item.stat(follow_symlinks=False)
                kind = "link" if stat.S_ISLNK(info.st_mode) else "dir" if stat.S_ISDIR(info.st_mode) else "file" if stat.S_ISREG(info.st_mode) else "other"
                entries.append({"path": WORKSPACE + "/" + rel, "name": item.name, "type": kind,
                                "size": info.st_size if kind == "file" else None, "modified": info.st_mtime,
                                "role": FILE_ROLES.get(rel), "editable": kind == "file" and editable(rel)})
                if kind == "dir": queue.append([*parts, item.name])
        finally: os.close(fd)
    return {"root": WORKSPACE, "exists": True, "entries": entries, "truncated": truncated}

def _raw(ident, rel):
    try: return _read(local_workspace(ident), rel, READ_MAX_BYTES)[0]
    except OSError: return None
