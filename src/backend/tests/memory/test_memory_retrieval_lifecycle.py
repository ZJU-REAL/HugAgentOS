"""A first turn stops waiting for a slow recall, and the recall still finishes as evidence."""

import asyncio

import core.agent.turn.memory.retrieval as retrieval
import pytest
from core.memory.recall.types import MemoryRetrievalResult


@pytest.mark.asyncio
async def test_a_recall_past_its_budget_is_left_running_and_still_recorded(monkeypatch):
    release = asyncio.Event()
    observed_timeouts = []

    async def slow_retrieval(*_args, **kwargs):
        observed_timeouts.append(kwargs.get("timeout_s"))
        await release.wait()
        return MemoryRetrievalResult.degraded_result("launched-late")

    async def empty_profile(*_args, **_kwargs):
        return ""

    monkeypatch.setattr(retrieval, "retrieve_memories_structured", slow_retrieval)
    monkeypatch.setattr(retrieval.profile, "get", empty_profile)
    task = retrieval.launch_memory_retrieval("u1", "hello")

    block = await retrieval.build_frozen_memory_block("u1", "default", task, budget_ms=1)
    assert (block.text, block.settled) == ("", False)
    assert observed_timeouts == [None]
    assert task.done() is False and retrieval.get_last_retrieval(task) is None

    release.set()
    await task
    assert retrieval.get_last_retrieval(task).degrade_reason == "launched-late"


@pytest.mark.asyncio
async def test_a_cancelled_recall_leaves_no_evidence():
    task = asyncio.create_task(asyncio.Event().wait())
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert retrieval.get_last_retrieval(task) is None
