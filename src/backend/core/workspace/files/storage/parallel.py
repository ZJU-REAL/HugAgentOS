"""Run independent blocking storage requests side by side."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Iterable, TypeVar

_WORKERS = 8

T = TypeVar("T")
R = TypeVar("R")


def each(fn: Callable[[T], R], items: Iterable[T]) -> list[R]:
    """``[fn(item) for item in items]``, up to eight at a time, results in order.

    For requests that do not depend on each other. The first failure is raised once the
    running requests end; requests not yet started are dropped. Blocking: call it off
    the event loop.
    """
    items = list(items)
    if len(items) < 2:
        return [fn(item) for item in items]
    with ThreadPoolExecutor(
        max_workers=min(_WORKERS, len(items)), thread_name_prefix="storage"
    ) as pool:
        futures = [pool.submit(fn, item) for item in items]
        try:
            return [future.result() for future in futures]
        except BaseException:
            for future in futures:
                future.cancel()
            raise
