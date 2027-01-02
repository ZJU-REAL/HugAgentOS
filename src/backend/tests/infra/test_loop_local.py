"""Per-loop values are built once per loop, closed at loop shutdown and never keep a loop alive."""
import asyncio
import gc
import weakref

from core.foundation.infra.concurrency.loop_local import loop_local


def test_one_value_per_loop_closed_at_shutdown():
    closed = []

    async def close(value):
        closed.append(value)

    slot = loop_local(object, close=close)

    async def twice():
        return slot.get(), slot.get()

    first, again = asyncio.run(twice())
    second, _ = asyncio.run(twice())
    assert first is again and first is not second
    assert closed == [first, second]


def test_a_value_bound_to_its_loop_does_not_keep_the_loop_alive():
    slot = loop_local(lambda: asyncio.Semaphore(1))
    loops = []

    async def use():
        loops.append(weakref.ref(asyncio.get_running_loop()))
        gate = slot.get()
        async with gate:
            waiter = asyncio.ensure_future(gate.acquire())  # binds the semaphore to the loop
            await asyncio.sleep(0)
        await waiter
        gate.release()

    asyncio.run(use())
    gc.collect()
    assert loops[0]() is None


def test_stale_values_are_replaced():
    slot = loop_local(lambda: {"closed": False}, stale=lambda value: value["closed"])

    async def run():
        first = slot.get()
        first["closed"] = True
        return first, slot.get()

    first, second = asyncio.run(run())
    assert first is not second
