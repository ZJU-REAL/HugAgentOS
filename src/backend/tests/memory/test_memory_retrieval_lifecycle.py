from core.agent_runtime.integrations import memory as memory_module

import asyncio

import core.agent_runtime.integrations.memory as memory
import core.agent_runtime.integrations.memory as M
import pytest
from core.memory.retrieval_types import MemoryRetrievalResult


@pytest.mark.asyncio
async def test_launch_path_leaves_internal_timeout_unowned_and_continues(monkeypatch):
    release = asyncio.Event()
    observed_timeouts = []

    async def slow_retrieval(*_args, **kwargs):
        observed_timeouts.append(kwargs.get("timeout_s"))
        await release.wait()
        return MemoryRetrievalResult.degraded_result("launched-late")

    async def empty_profile(*_args, **_kwargs):
        return ""

    monkeypatch.setattr(memory, "retrieve_memories_structured", slow_retrieval)
    monkeypatch.setattr(M.profile, "get", empty_profile)
    task = await memory_module.launch_memory_retrieval("u1", "hello", True, budget_ms=1)

    assert (await memory_module.build_frozen_memory_block("u1", "default", task)).text == ""
    assert observed_timeouts == [None]
    assert task.done() is False
    assert memory_module.get_retrieval_state(task) == "timed_out_running"

    release.set()
    await task
    await asyncio.sleep(0)
    assert memory_module.get_retrieval_state(task) == "completed_after_timeout"
    assert memory_module.get_last_retrieval(task).degrade_reason == "launched-late"


@pytest.mark.asyncio
async def test_explicitly_cancelled_retrieval_records_cancelled():
    async def never_finishes():
        await asyncio.Event().wait()

    task = asyncio.create_task(never_finishes())
    memory_module.track_memory_retrieval(task)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0)

    assert memory_module.get_retrieval_state(task) == "cancelled"
