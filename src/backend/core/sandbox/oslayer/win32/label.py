"""Mandatory integrity labels on the filesystem, the other half of the token.

A low-integrity process may write an object only if the object's own label is
Low. Windows treats an unlabeled object as Medium, so out of the box the sandbox
can write nothing; each writable root gets an inheritable Low label and each
read-only carve-out inside it an explicit Medium one. Explicit beats inherited:
re-labeling the root later leaves the carve-out alone, and the carve-out's own
children inherit Medium from it. Neither label needs a privilege the desktop's
own user lacks — a *protected* SACL would.

By default a label only stops writing from below. The label on what the sandbox
may not read adds "no read up", which stops opening it at all.

A label is read back before it is written, and that is not an optimisation:
``SetNamedSecurityInfoW`` propagates an inheritable entry to every existing
child, so re-applying one that is already there means walking the whole
workspace on every single command.
"""

from __future__ import annotations

import ctypes
import re
from contextlib import contextmanager
from ctypes import wintypes
from typing import NamedTuple

from . import ffi

NO_WRITE_UP = frozenset({"NW"})
NO_READ_UP = frozenset({"NW", "NR"})

_LABEL_ACE = re.compile(r"\(ML;(?P<flags>[A-Z]*);(?P<policy>[A-Z]*);;;(?P<level>[^)]+)\)")


class Label(NamedTuple):
    level: str
    policy: frozenset[str]


WRITABLE = Label(ffi.LOW_INTEGRITY, NO_WRITE_UP)
READ_ONLY = Label(ffi.MEDIUM_INTEGRITY, NO_WRITE_UP)
NO_READ = Label(ffi.MEDIUM_INTEGRITY, NO_READ_UP)


def label_writable(path: str) -> None:
    """Let low-integrity processes write ``path`` and everything below it."""
    _ensure(path, WRITABLE)


def label_read_only(path: str) -> None:
    """``path`` and below may be read but not written, whatever surrounds it."""
    _ensure(path, READ_ONLY)


def label_readable(path: str) -> None:
    """Undo "no read up" on ``path`` and below, where it was created inside a closed directory."""
    if any("NR" in ace["policy"] for ace in _LABEL_ACE.finditer(current_label(path))):
        _ensure(path, READ_ONLY)


def label_no_read(path: str) -> None:
    """Keep low-integrity processes from reading ``path`` and everything below it.

    The neighbours of a live database come and go; one that is gone needs nothing.
    """
    with _ignoring_missing():
        _ensure(path, NO_READ)


def remove_label(path: str) -> None:
    """Undo :func:`label_writable`, so ``path`` follows its surroundings again."""
    with _ignoring_missing():
        if explicit_label(path) == WRITABLE:
            _write(path, "")


@contextmanager
def _ignoring_missing():
    try:
        yield
    except ffi.Win32Error as error:
        if error.code not in (ffi.ERROR_FILE_NOT_FOUND, ffi.ERROR_PATH_NOT_FOUND):
            raise


def current_label(path: str) -> str:
    """The path's label as SDDL, e.g. ``S:(ML;OICI;NW;;;LW)``; inherited entries carry ``ID``."""
    descriptor = ctypes.c_void_p()
    ffi.check_status(
        ffi.GetNamedSecurityInfoW(
            path,
            ffi.SE_FILE_OBJECT,
            ffi.LABEL_SECURITY_INFORMATION,
            None,
            None,
            None,
            None,
            ctypes.byref(descriptor),
        ),
        "GetNamedSecurityInfoW",
    )
    try:
        text = ctypes.c_wchar_p()
        ffi.check(
            ffi.ConvertSecurityDescriptorToStringSecurityDescriptorW(
                descriptor,
                ffi.SDDL_REVISION_1,
                ffi.LABEL_SECURITY_INFORMATION,
                ctypes.byref(text),
                None,
            ),
            "ConvertSecurityDescriptorToStringSecurityDescriptorW",
        )
        try:
            return text.value or ""
        finally:
            ffi.LocalFree(ctypes.cast(text, ctypes.c_void_p))
    finally:
        ffi.LocalFree(descriptor)


def explicit_label(path: str) -> Label | None:
    """The inheritable label set on ``path`` itself, ignoring what it inherited."""
    for ace in _LABEL_ACE.finditer(current_label(path)):
        flags = set(re.findall("..", ace["flags"]))
        if {"OI", "CI"} <= flags and "ID" not in flags:
            return Label(ace["level"], frozenset(re.findall("..", ace["policy"])))
    return None


def _ensure(path: str, label: Label) -> None:
    if explicit_label(path) != label:
        _write(path, f"(ML;OICI;{''.join(sorted(label.policy))};;;{label.level})")


def _write(path: str, entry: str) -> None:
    descriptor = ctypes.c_void_p()
    ffi.check(
        ffi.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            "S:" + entry, ffi.SDDL_REVISION_1, ctypes.byref(descriptor), None
        ),
        "ConvertStringSecurityDescriptorToSecurityDescriptorW",
    )
    try:
        present = wintypes.BOOL()
        sacl = ctypes.c_void_p()
        defaulted = wintypes.BOOL()
        ffi.check(
            ffi.GetSecurityDescriptorSacl(
                descriptor, ctypes.byref(present), ctypes.byref(sacl), ctypes.byref(defaulted)
            ),
            "GetSecurityDescriptorSacl",
        )
        ffi.check_status(
            ffi.SetNamedSecurityInfoW(
                path, ffi.SE_FILE_OBJECT, ffi.LABEL_SECURITY_INFORMATION, None, None, None, sacl
            ),
            "SetNamedSecurityInfoW",
        )
    finally:
        ffi.LocalFree(descriptor)


__all__ = [
    "current_label",
    "explicit_label",
    "label_no_read",
    "label_read_only",
    "label_readable",
    "label_writable",
    "remove_label",
]
