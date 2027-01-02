"""Finish decisions pin artifacts only at the completed-reply boundary."""

import pytest

from core.agent.context.additions.workspace_hooks import WorkspacePinHook
from core.foundation.harness.hooks import HookSpec, HookStage
from core.agent.loop.hooks.context_hook_adapter import finish_context_hooks
from tests.orchestration.hook_support import make_adapter
from types import SimpleNamespace


class _Deliveries:
    """Accepts every file; ``fail`` makes it refuse them."""

    def __init__(self):
        self.fail, self.delivered, self.settled = False, [], 0

    async def deliver(self, file_ids):
        if self.fail:
            return [], [{"file_id": f, "error": "x"} for f in file_ids]
        self.delivered += file_ids
        return [{"file_id": f} for f in file_ids], []

    async def settle(self):
        self.settled += 1


def finish_adapter(ids):
    policy = WorkspacePinHook()
    policy.seen.update(ids)
    adapter = make_adapter(HookSpec("finish-pin", HookStage.BEFORE_FINISH, policy.finish,
                                mutable_fields=frozenset({"pin_file_ids"})))
    adapter.deliveries = _Deliveries()
    return adapter


async def _drive(adapter, *, events=()):
    async def next_handler(**kwargs):
        for event in events:
            yield event
    agent = SimpleNamespace(state=SimpleNamespace(run_id="finish-test", context=[]))
    if events:
        # A reasoning step that requests a tool is not a finish boundary.
        async for _ in adapter.on_reasoning(agent, {}, next_handler):
            pass
    else:
        await finish_context_hooks(adapter, agent, None)


@pytest.fixture(autouse=True)
def nothing_pinned(monkeypatch):
    import core.agent.loop.pinned_files as ws
    monkeypatch.setattr(ws, "get_pinned_file_ids", lambda: [])
    monkeypatch.setattr(ws, "agent_pinned", lambda: False)


@pytest.mark.asyncio
async def test_auto_pin_when_finish_with_unpinned():
    """No tool call + an unpinned file_id present → directly deliver it."""
    mw = finish_adapter(["abc123", "def456"])
    await _drive(mw, events=[])
    assert mw.deliveries.delivered == ["abc123", "def456"]


@pytest.mark.asyncio
async def test_failed_pin_does_not_disarm_guard():
    """When delivery fails entirely, completion is not recorded — so it can retry on the next chance."""
    mw = finish_adapter(["abc123"])
    mw.deliveries.fail = True
    await _drive(mw, events=[])
    mw.deliveries.fail = False
    await _drive(mw, events=[])
    assert mw.deliveries.delivered == ["abc123"]


@pytest.mark.asyncio
async def test_already_pinned_no_op(monkeypatch):
    """All file_ids are already pinned → do not pin again."""
    import core.agent.loop.pinned_files as ws
    monkeypatch.setattr(ws, "get_pinned_file_ids", lambda: ["abc123"])
    mw = finish_adapter(["abc123"])
    await _drive(mw, events=[])
    assert mw.deliveries.delivered == []


@pytest.mark.asyncio
async def test_delivered_files_are_settled_only_after_commands_ran():
    import core.agent.loop.pinned_files as ws
    mw = finish_adapter([])
    with ws.scope():
        await _drive(mw, events=[])
        assert mw.deliveries.settled == 0
        ws.mark_commands_ran()
        await _drive(mw, events=[])
        assert mw.deliveries.settled == 1
