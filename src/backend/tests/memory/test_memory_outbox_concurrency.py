"""The outbox serves users side by side and keeps each user's jobs in order."""

import asyncio

import pytest
from core.foundation.db.models import MemoryOutbox
from core.memory import outbox as O
from core.memory.context import MemoryContext
from core.memory.outbox import jobs as outbox_jobs
from tests.memory.outbox_test_support import _add_assistant_message


def _enqueue(state, user: str, message: str) -> None:
    _add_assistant_message(state["factory"], message)
    O.enqueue_pipeline_job(
        MemoryContext(user_id=user, message_id=message, write_enabled=True), message, "ok"
    )


@pytest.fixture
def extraction(outbox_env, monkeypatch):
    """Extraction that lasts until its message is released, and what is running meanwhile."""
    factory = outbox_env(bg_max_concurrency=2)
    state = {"running": [], "log": [], "release": {}, "factory": factory}

    async def extract(payload):
        message = payload["user_message"]
        state["running"].append(message)
        state["log"].append(message)
        await state["release"].setdefault(message, asyncio.Event()).wait()
        state["running"].remove(message)
        return {}

    monkeypatch.setattr(outbox_jobs, "_extract_candidates", extract)
    monkeypatch.setattr(
        outbox_jobs, "_report_settlement", lambda *_a, **_k: {"state": "settled", "entries": []}
    )
    return state


async def _until(condition) -> None:
    async with asyncio.timeout(10):
        while not condition():
            await asyncio.sleep(0.01)


def _release(state, *messages) -> None:
    for message in messages:
        state["release"].setdefault(message, asyncio.Event()).set()


async def test_a_slow_user_does_not_hold_up_another(extraction):
    for user, message in (("a", "a1"), ("a", "a2"), ("b", "b1"), ("c", "c1")):
        _enqueue(extraction, user, message)
    drain = asyncio.create_task(O.drain_outbox(worker_id="w"))
    # Two places: a2 waits for a1, so b takes the second one, and c the one b leaves.
    await _until(lambda: sorted(extraction["running"]) == ["a1", "b1"])
    _release(extraction, "b1")
    await _until(lambda: sorted(extraction["running"]) == ["a1", "c1"])
    _release(extraction, "a1", "a2", "c1")
    await drain
    log = extraction["log"]
    assert sorted(log) == ["a1", "a2", "b1", "c1"] and log.index("a1") < log.index("a2")
    with extraction["factory"]() as db:
        assert {status for (status,) in db.query(MemoryOutbox.status)} == {"succeeded"}


async def test_a_job_admitted_meanwhile_starts_at_once(extraction):
    _enqueue(extraction, "a", "a1")
    wake = asyncio.Event()
    drain = asyncio.create_task(O.drain_outbox(worker_id="w", wake=wake))
    await _until(lambda: sorted(extraction["running"]) == ["a1"])
    _enqueue(extraction, "b", "b1")
    wake.set()
    await _until(lambda: sorted(extraction["running"]) == ["a1", "b1"])
    _release(extraction, "a1", "b1")
    await drain


async def test_stopping_the_drain_stops_its_jobs(extraction):
    _enqueue(extraction, "a", "a1")
    drain = asyncio.create_task(O.drain_outbox(worker_id="w"))
    await _until(lambda: sorted(extraction["running"]) == ["a1"])
    before = asyncio.all_tasks()
    drain.cancel()
    with pytest.raises(asyncio.CancelledError):
        await drain
    assert not [
        task for task in before if task.get_name().startswith("memory-outbox:") and not task.done()
    ]
