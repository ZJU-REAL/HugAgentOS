"""Cross-platform directory links (NTFS junctions on Windows, symlinks on POSIX)."""

from __future__ import annotations

import ntpath
import os
import stat
from functools import wraps
from pathlib import Path
from typing import Iterable, Optional

_IS_WINDOWS = os.name == "nt"
_WIN_PREFIX = "\\\\?\\"


class LinkError(RuntimeError):
    """A directory link could not be created, read or removed."""


class LinkTargetOutsideRoot(LinkError):
    """Refused: the target does not live under any allowed root."""


def _link_errors(action: str):
    def decorate(operation):
        @wraps(operation)
        def wrapped(*args, **kwargs):
            try:
                return operation(*args, **kwargs)
            except OSError as exc:
                path = args[0] if args else kwargs.get("path", kwargs.get("link", ""))
                raise LinkError(f"cannot {action} directory link {path}: {exc}") from exc

        return wrapped

    return decorate


def strip_windows_prefix(raw: str) -> str:
    if raw.startswith("\\\\?\\UNC\\"):
        return "\\\\" + raw[8:]
    return raw[len(_WIN_PREFIX) :] if raw.startswith(_WIN_PREFIX) else raw


def extended_windows_path(raw: str) -> str:
    raw = ntpath.abspath(raw)
    if raw.startswith(_WIN_PREFIX):
        return raw
    return ("\\\\?\\UNC\\" + raw[2:]) if raw.startswith("\\\\") else (_WIN_PREFIX + raw)


def native_path(path: Path) -> Path:
    return Path(extended_windows_path(str(path))) if _IS_WINDOWS else path


def _resolved(path: Path) -> Path:
    raw = os.path.realpath(native_path(path))
    return Path(strip_windows_prefix(raw) if _IS_WINDOWS else raw)


def _lstat(path: Path) -> Optional[os.stat_result]:
    try:
        return os.lstat(native_path(path))
    except FileNotFoundError:
        return None


@_link_errors("inspect")
def is_directory_link(path: Path) -> bool:
    st = _lstat(path)
    if st is None:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    return bool(getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT) if _IS_WINDOWS else False


@_link_errors("read")
def read_directory_link(path: Path) -> Optional[Path]:
    if not is_directory_link(path):
        return None
    raw = os.readlink(native_path(path))
    target = Path(strip_windows_prefix(raw) if _IS_WINDOWS else raw)
    return Path(os.path.normpath(target if target.is_absolute() else path.parent / target))


def _within(path: Path, root: Path) -> bool:
    try:
        Path(os.path.normcase(_resolved(path))).relative_to(os.path.normcase(_resolved(root)))
        return True
    except ValueError:
        return False


@_link_errors("validate")
def assert_target_allowed(target: Path, allowed_roots: Iterable[Path]) -> None:
    roots = list(allowed_roots)
    if not any(_within(target, root) for root in roots):
        raise LinkTargetOutsideRoot(f"link target {target} is outside the allowed roots {[str(r) for r in roots]}")


@_link_errors("remove")
def remove_directory_link(path: Path) -> None:
    if not is_directory_link(path):
        if native_path(path).exists():
            raise LinkError(f"{path} is a real directory, not a link; refusing to remove")
        return
    os.rmdir(native_path(path)) if _IS_WINDOWS else os.unlink(path)


def _create_windows_junction(link: Path, target: Path) -> None:
    import ctypes
    import struct
    from ctypes import wintypes

    raw = str(target)
    sub = ("\\??\\UNC\\" + raw[2:] if raw.startswith("\\\\") else "\\??\\" + raw).encode("utf-16-le")
    prt = raw.encode("utf-16-le")
    data = struct.pack("<HHHH", 0, len(sub), len(sub) + 2, len(prt)) + sub + b"\0\0" + prt + b"\0\0"
    record = struct.pack("<LHH", 0xA0000003, len(data), 0) + data
    if len(record) > 16 * 1024:
        raise OSError("junction target exceeds the Windows reparse-record limit")
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k.CreateFileW.restype = wintypes.HANDLE
    k.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    k.DeviceIoControl.restype = wintypes.BOOL
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    native_link = native_path(link)
    native_link.mkdir()
    handle = k.CreateFileW(str(native_link), 0x40000000, 7, None, 3, 0x02200000, None)
    invalid = ctypes.c_void_p(-1).value
    try:
        if handle == invalid:
            raise ctypes.WinError(ctypes.get_last_error())
        buf, returned = ctypes.create_string_buffer(record), wintypes.DWORD()
        if not k.DeviceIoControl(handle, 0x000900A4, buf, len(record), None, 0, ctypes.byref(returned), None):
            raise ctypes.WinError(ctypes.get_last_error())
    except Exception:
        if handle != invalid:
            k.CloseHandle(handle)
            handle = invalid
        try:
            native_link.rmdir()
        except OSError:
            pass
        raise
    finally:
        if handle != invalid:
            k.CloseHandle(handle)


@_link_errors("create")
def create_directory_link(link: Path, target: Path, *, allowed_roots: Iterable[Path]) -> None:
    if not native_path(target).is_dir():
        raise LinkError(f"link target does not exist or is not a directory: {target}")
    assert_target_allowed(target, allowed_roots)
    if _lstat(link) is not None:
        raise LinkError(f"link path already exists: {link}")
    if not native_path(link.parent).is_dir():
        native_path(link.parent).mkdir(parents=True, exist_ok=True)
    if _IS_WINDOWS:
        try:
            _create_windows_junction(link, _resolved(target))
        except OSError as exc:
            raise LinkError(f"cannot create junction {link} -> {target}: {exc}") from exc
        return
    try:
        os.symlink(os.path.relpath(target.resolve(), link.parent.resolve()), link, target_is_directory=True)
    except OSError as exc:
        raise LinkError(f"cannot create symlink {link} -> {target}: {exc}") from exc


@_link_errors("update")
def ensure_directory_link(link: Path, target: Path, *, allowed_roots: Iterable[Path]) -> bool:
    allowed_roots = tuple(allowed_roots)
    if _lstat(link) is None:
        create_directory_link(link, target, allowed_roots=allowed_roots)
        return True
    wanted = Path(os.path.normpath(_resolved(target)))
    assert_target_allowed(wanted, allowed_roots)
    if not native_path(wanted).is_dir():
        raise LinkError(f"link target does not exist or is not a directory: {wanted}")
    if (current := read_directory_link(link)) is not None:
        if Path(os.path.normcase(_resolved(current))) == Path(os.path.normcase(_resolved(wanted))):
            return False
        remove_directory_link(link)
    elif _lstat(link) is not None:
        raise LinkError(f"{link} exists and is not a link; refusing to replace user data")
    create_directory_link(link, wanted, allowed_roots=allowed_roots)
    return True
