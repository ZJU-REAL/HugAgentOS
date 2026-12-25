"""Applying a Windows low-integrity sandbox plan at process spawn."""

from __future__ import annotations

import asyncio
import json
import os
import threading
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field

TEMP_ENV_KEYS = ("TEMP", "TMP")
ROOTS_FILENAME = "sandbox_labeled_roots.json"


def root_key(path: str) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(path)))


class LabeledRoots:
    def __init__(self, state_dir: str) -> None:
        self._path = os.path.join(state_dir, ROOTS_FILENAME)

    def load(self) -> set[str]:
        try:
            with open(self._path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return set()
        return {str(item) for item in data} if isinstance(data, list) else set()

    def save(self, roots: set[str]) -> None:
        os.makedirs(os.path.dirname(self._path), exist_ok=True)
        temporary = self._path + ".tmp"
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(sorted(roots), handle, ensure_ascii=False, indent=2)
        os.replace(temporary, self._path)


def apply_labels(plan: dict) -> set[str]:
    """Label this plan's paths and remove stale writable labels not in use."""
    from .win32.label import (
        label_no_read, label_read_only, label_readable, label_writable, remove_label,
    )

    roots = {root_key(root["path"]): root for root in plan.get("writable_roots") or []}
    opened = set(roots)
    store = LabeledRoots(plan["state_dir"])
    labeled = store.load()
    in_use = {key for key, count in process_state().IN_USE.items() if count > 0}
    stale = labeled - opened - in_use
    recorded = labeled | opened
    if recorded != labeled:
        store.save(recorded)
    for key in stale:
        remove_label(key)
    for root in roots.values():
        label_writable(root["path"])
        for read_only in root.get("read_only") or ():
            label_read_only(read_only)
    for path in plan.get("readable") or ():
        label_readable(path)
    for path in plan.get("no_read") or ():
        label_no_read(path)
    if stale:
        store.save(recorded - stale)
    return opened


def child_environment(plan: dict, env: dict) -> dict:
    scratch = plan.get("scratch_dir")
    return {**env, **{key: scratch for key in TEMP_ENV_KEYS}} if scratch else dict(env)


def _sandbox_token():
    if process_state().TOKEN is None:
        from .win32 import ffi
        from .win32.token import create_low_integrity_token, open_current_process_token

        base_token = open_current_process_token()
        try:
            process_state().TOKEN = create_low_integrity_token(base_token)
        finally:
            ffi.CloseHandle(base_token)
    return process_state().TOKEN


def hold_labels(plan: dict) -> Callable[[], None]:
    scratch = plan.get("scratch_dir")
    if scratch:
        os.makedirs(scratch, exist_ok=True)
    with process_state().LOCK:
        keys = apply_labels(plan)
        process_state().IN_USE.update(keys)

    def release() -> None:
        with process_state().LOCK:
            process_state().IN_USE.subtract(keys)

    return release


async def spawn_confined(
    plan: dict, command: list, *, cwd: str | None, env: dict, stdin: int, stdout: int, stderr: int,
):
    from .win32.spawn import spawn_with_token

    labeling = asyncio.ensure_future(asyncio.to_thread(hold_labels, plan))
    try:
        release = await asyncio.shield(labeling)
    except asyncio.CancelledError:
        labeling.add_done_callback(lambda done: done.result()() if done.exception() is None else None)
        raise
    try:
        return spawn_with_token(
            _sandbox_token(), command, cwd=cwd, env=child_environment(plan, env),
            stdin=stdin, stdout=stdout, stderr=stderr, on_close=release,
        )
    except BaseException:
        release()
        raise


__all__ = [
    "LabeledRoots", "ROOTS_FILENAME", "TEMP_ENV_KEYS",
    "apply_labels", "child_environment", "hold_labels", "root_key", "spawn_confined",
]


@dataclass
class WindowsRuntimeState:
    LOCK: object = field(default_factory=threading.Lock)
    IN_USE: Counter[str] = field(default_factory=Counter)
    TOKEN: object = None


_STATE = WindowsRuntimeState()


def process_state() -> WindowsRuntimeState:
    return _STATE
