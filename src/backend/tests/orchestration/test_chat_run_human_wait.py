"""ChatRun liveness and replay-retention contract for human waits."""

import asyncio

import core.chat.worker.inactivity as inactivity
import pytest
from core.agent.interaction import human_interaction


@pytest.mark.asyncio
async def test_human_wait_heartbeat_keeps_watchdog_alive(monkeypatch):
    async def delayed_content():
        for _ in range(5):
            await asyncio.sleep(0.01)
            yield {"type": "heartbeat"}
        yield {"type": "content", "delta": "done"}

    monkeypatch.setattr(human_interaction, "has_pending", lambda _chat_id: True)
    items = []
    async for item in inactivity.with_inactivity_timeout(
        delayed_content(),
        0.02,
        is_activity=lambda item: inactivity.is_chat_run_activity(
            item,
            "chat-waiting",
        ),
    ):
        items.append(item)
    assert items[-1]["type"] == "content"


@pytest.mark.asyncio
async def test_transport_heartbeat_without_human_wait_still_times_out(monkeypatch):
    async def only_heartbeats():
        while True:
            await asyncio.sleep(0.005)
            yield {"type": "heartbeat"}

    monkeypatch.setattr(human_interaction, "has_pending", lambda _chat_id: False)
    with pytest.raises(TimeoutError, match="无有效输出"):
        async for _ in inactivity.with_inactivity_timeout(
            only_heartbeats(),
            0.02,
            is_activity=lambda item: inactivity.is_chat_run_activity(
                item,
                "chat-not-waiting",
            ),
        ):
            pass
