"""A sidecar that could not be restarted once is retried, not forgotten."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from core.foundation.infra.local_runtime import supervisor as module


class _Stop(Exception):
    pass


async def test_failed_restart_is_tried_again(monkeypatch):
    dead = SimpleNamespace(pid=1, returncode=1)
    alive = SimpleNamespace(pid=2, returncode=None)
    supervisor = module.SidecarSupervisor()
    supervisor.procs.append(("script_runner", dead))
    supervisor.specs["script_runner"] = ["runner"]
    attempts = []

    async def spawn(label, argv, *, require_registered=False):
        attempts.append(label)
        if len(attempts) == 1:
            return None
        supervisor.procs.append((label, alive))
        return alive

    sleeps = []

    async def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) > 6:
            raise _Stop

    monkeypatch.setattr(supervisor, "spawn", spawn)
    monkeypatch.setattr(module.asyncio, "sleep", sleep)
    with pytest.raises(_Stop):
        await supervisor.supervise()
    assert attempts == ["script_runner", "script_runner"]
    assert supervisor.procs == [("script_runner", alive)]
