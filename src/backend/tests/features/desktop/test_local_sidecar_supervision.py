"""A sidecar that could not be restarted once is retried, not forgotten."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import core.infra.local_runtime.lifecycle as lifecycle
import core.infra.local_runtime.startup as host


class _Stop(Exception):
    pass


async def test_failed_restart_is_tried_again(monkeypatch):
    dead = SimpleNamespace(pid=1, returncode=1)
    alive = SimpleNamespace(pid=2, returncode=None)
    monkeypatch.setattr(host, "_PROCS", [("script_runner", dead)])
    monkeypatch.setattr(host, "_SPECS", {"script_runner": ["runner"]})
    monkeypatch.setattr(host, "_SHUTTING_DOWN", False)
    attempts = []

    async def spawn(label, argv, *, require_registered=False):
        attempts.append(label)
        if len(attempts) == 1:
            return None
        host._PROCS.append((label, alive))
        return alive

    sleeps = []

    async def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) > 6:
            raise _Stop

    monkeypatch.setattr(lifecycle, "_spawn", spawn)
    monkeypatch.setattr(lifecycle.asyncio, "sleep", sleep)
    with pytest.raises(_Stop):
        await lifecycle._supervise_sidecars()
    assert attempts == ["script_runner", "script_runner"]
    assert host._PROCS == [("script_runner", alive)]
