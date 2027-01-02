"""Keep a lease alive while its holder works."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
from typing import AsyncIterator, Callable, Optional


def renewal_interval(lease_seconds: int, *, floor: float) -> float:
    """Three renewals per lease, at most 30 seconds and at least *floor* apart."""
    return max(floor, min(30.0, lease_seconds / 3))


async def renew_until_lost(renew: Callable[[], bool], interval: float) -> None:
    """Call *renew* every *interval* seconds; return once it reports the lease gone.

    ``renew`` is a synchronous UPDATE. It runs off the event loop: whenever that row is
    locked by another transaction the call waits inside the driver, and waiting *on the
    loop* freezes every coroutine in the process, including the one holding the lock,
    which then can never commit and release it. A blocked renewal must only cost this
    holder its lease, never the whole backend.
    """
    while True:
        await asyncio.sleep(interval)
        if not await asyncio.to_thread(renew):
            return


@asynccontextmanager
async def renewing(
    renew: Callable[[], bool], interval: float, *, on_lost: Optional[Callable[[], object]] = None
) -> AsyncIterator[asyncio.Event]:
    """Renew a lease while the body runs. The yielded event is set once it is lost.

    A renewal that raises counts as lost: ownership that cannot be proven is not ownership.
    """
    lost = asyncio.Event()

    async def _beat() -> None:
        with suppress(Exception):
            await renew_until_lost(renew, interval)
        lost.set()
        if on_lost is not None:
            on_lost()

    heartbeat = asyncio.create_task(_beat())
    try:
        yield lost
    finally:
        heartbeat.cancel()
        with suppress(asyncio.CancelledError):
            await heartbeat
