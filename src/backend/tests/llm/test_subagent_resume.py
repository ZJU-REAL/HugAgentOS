"""Resumable sub-agent sessions and the prompt rules that drive them."""

import pytest
from core.agent.subagents import sessions
from core.foundation.infra.ephemeral import LocalEphemeralState


@pytest.fixture
def saved(monkeypatch):
    """Save a context as u1's worker, on the in-process backend; returns its loader."""
    state = LocalEphemeralState()
    monkeypatch.setattr(sessions, "get_ephemeral_state", lambda: state)

    async def save(messages):
        handle = sessions.new_handle()
        owner = {"agent_id": "builtin.worker", "user_id": "u1"}
        assert await sessions.save(handle=handle, chat_id="c1", messages=messages, **owner)
        return lambda **other: sessions.load(**{"handle": handle, **owner, **other})

    return save


async def test_saved_context_comes_back_only_for_the_same_agent_and_user(saved):
    messages = [{"role": "user", "content": "任务"}, {"role": "assistant", "content": "第 1 步"}]
    load = await saved(messages)
    assert await load() == messages
    for other in (
        {"agent_id": "builtin.explorer"},
        {"user_id": "u2"},
        {"handle": "sub-nope"},
    ):
        assert await load(**other) is None


async def test_oversized_context_is_trimmed_but_keeps_the_original_task(saved):
    bulky = [{"role": "user", "content": "原始任务"}]
    bulky += [{"role": "assistant", "content": "x" * 20000} for _ in range(60)]
    loaded = await (await saved(bulky))()
    assert loaded[0]["content"] == "原始任务" and len(loaded) < len(bulky)
