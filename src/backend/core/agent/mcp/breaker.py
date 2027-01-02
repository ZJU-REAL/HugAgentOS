"""Which MCP servers recently failed, and when each may be tried again."""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass

_DEFAULT_COOLDOWN = 30.0
_MAX_COOLDOWN = 300.0
_MAX_ENTRIES = 1024


class ServerSkipped(RuntimeError):
    """Discovery skipped while the server is in failure cooldown."""

    def __init__(self, retry_in):
        self.retry = (
            f"将在 {max(1, round(retry_in))} 秒后重试"
            if retry_in is not None
            else "其他会话正在重试"
        )
        super().__init__("近期连接失败，暂时跳过，" + self.retry)


@dataclass
class _Failure:
    name: str
    until: float
    streak: int
    retrying: bool = False


_lock = threading.Lock()
# By fuse: the server, where it is and the credential it is reached with.
_failures: dict[str, _Failure] = {}


def seconds_from_env(env, default):
    try:
        value = float(os.getenv(env, ""))
    except ValueError:
        return default
    return value if value >= 0 else default


def admit(fuse):
    """Raise ``ServerSkipped`` while the server cools down; afterwards let one caller retry."""
    with _lock:
        if (failure := _failures.get(fuse)) is None:
            return
        if (remaining := failure.until - time.monotonic()) > 0:
            raise ServerSkipped(remaining)
        if failure.retrying:
            raise ServerSkipped(None)
        failure.retrying = True


def record_failure(name, fuse):
    """Cool the server down, twice as long after every failure in a row."""
    base = seconds_from_env("MCP_DISCOVERY_COOLDOWN_SECONDS", _DEFAULT_COOLDOWN)
    with _lock:
        now = time.monotonic()
        previous = _failures.pop(fuse, None)
        streak = previous.streak + 1 if previous else 1
        cooldown = min(base * 2 ** (streak - 1), _MAX_COOLDOWN)
        _failures[fuse] = _Failure(name, now + cooldown, streak)
        # A failure past its cooldown still carries the streak for the next attempt;
        # one idle for a full maximum cooldown beyond that is forgotten.
        for key in [
            k for k, f in _failures.items() if not f.retrying and f.until + _MAX_COOLDOWN <= now
        ]:
            del _failures[key]
        while len(_failures) > _MAX_ENTRIES:
            del _failures[next(iter(_failures))]


def retry_abandoned(fuse):
    """The admitted retry ended without saying anything about the server."""
    with _lock:
        if (failure := _failures.get(fuse)) is not None:
            failure.retrying = False


def record_success(name):
    with _lock:
        for key in [k for k, f in _failures.items() if f.name == name]:
            del _failures[key]


def reset():
    with _lock:
        _failures.clear()
