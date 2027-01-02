"""A follower must end even when one cancellation is lost (asyncio.wait_for on Python 3.11)."""

import asyncio

import pytest
from core.foundation.infra.concurrency.background import stop_task


async def test_a_task_that_loses_the_first_cancellation_is_still_stopped():
    lost = []

    async def follow():
        while True:
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                if lost:
                    raise
                lost.append(True)

    task = asyncio.create_task(follow())
    await asyncio.sleep(0)
    await asyncio.wait_for(stop_task(task), 5)
    assert task.cancelled() and lost


@pytest.mark.parametrize("error", [None, ValueError("already over")])
async def test_a_task_that_already_ended_is_left_alone(error):
    async def work():
        if error:
            raise error

    task = asyncio.create_task(work())
    await asyncio.sleep(0)
    await stop_task(task)
    assert not task.cancelled()
