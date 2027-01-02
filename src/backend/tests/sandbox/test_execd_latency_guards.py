"""execd v1.0.17 workaround: a status read can race the command launch."""

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core.workspace.sandbox.providers.opensandbox.commands import OpenSandboxHandle


class _Commands:
    def __init__(self, misses):
        self.misses = misses

    async def get_command_status(self, _id):
        if self.misses:
            self.misses -= 1
            raise RuntimeError("Get command status failed: command not found: abc")
        return SimpleNamespace(running=False, exit_code=0, error=None)

    async def get_background_command_logs(self, _id, cursor=0):
        return SimpleNamespace(cursor=3, content="ok\n")


def _handle(commands, launched_at):
    handle = OpenSandboxHandle(
        SimpleNamespace(name="opensandbox"), SimpleNamespace(session_id="s"),
        commands, "abc", launched_at=launched_at,
    )
    handle.touch = AsyncMock()
    return handle


async def test_status_miss_right_after_launch_reads_as_still_starting():
    handle = _handle(_Commands(misses=1), launched_at=time.monotonic())
    assert await handle.poll() == ("", "", None)
    assert await handle.poll() == ("ok\n", "", 0)


@pytest.mark.parametrize("launched_at", [-10, None], ids=["window-passed", "recovered-handle"])
async def test_status_miss_outside_the_window_is_an_error(launched_at):
    if launched_at is not None:
        launched_at += time.monotonic()
    with pytest.raises(RuntimeError, match="command not found"):
        await _handle(_Commands(misses=1), launched_at=launched_at).poll()
