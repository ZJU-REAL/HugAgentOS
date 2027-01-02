"""进程内的「脱钩后台任务」的唯一归属。

业务代码就地 ``asyncio.create_task(...)`` 会把调用方的执行环境（在事件循环上，还是在
FastAPI 的线程池里）泄漏进业务逻辑：路由从 ``async def`` 改成 ``def`` 就成片失效，各处
自己的兜底（丢弃、返回 False、改用 ``asyncio.run``）又让失效不报。所以这里只做两件事，
并且**不提供任何兜底**：

- ``spawn`` 必须在事件循环上调用，不在就抛 ``RuntimeError``。拿不到循环说明调用方选错了
  机制——需要跨请求存活的工作属于数据库队列（见 ``_worker_base``）。悄悄降级只会把
  「派发就没成功」伪装成「任务跑失败了」。
- 持有强引用直到任务结束：返回值没人持有时，CPython 可能在任务跑完前把它回收掉，
  表现为后台工作随机不执行。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Callable, Coroutine, Iterable, List, Set, TypeVar

from core.foundation.infra.failures import record_best_effort_failure
from core.foundation.infra.logging import get_logger

logger = get_logger(__name__)

T = TypeVar("T")


def spawn(coro: Coroutine[Any, Any, Any], *, name: str) -> asyncio.Task:
    """把 *coro* 挂到当前事件循环后台执行，返回值不必接收。

    *name* 会出现在任务名和失败日志里，排查时据此定位是谁派发的。
    """
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        coro.close()
        raise RuntimeError(
            f"spawn({name}) 必须在事件循环上调用；同步路由跑在线程池里，"
            "需要跨请求存活的工作请落库交给队列工人"
        ) from None

    task = loop.create_task(coro, name=name)
    process_state().tasks.add(task)
    task.add_done_callback(_forget)
    return task


def _forget(task: asyncio.Task) -> None:
    process_state().tasks.discard(task)
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.warning("background_task_failed", task=task.get_name(), error=str(exc))


@dataclass
class BackgroundState:
    tasks: Set[asyncio.Task] = field(default_factory=set)


_STATE = BackgroundState()


def process_state() -> BackgroundState:
    return _STATE


async def stop_task(task: asyncio.Task) -> None:
    """Cancel ``task`` and return once it has ended; its outcome is not raised.

    One ``cancel()`` is not enough on Python 3.11: ``asyncio.wait_for`` drops a cancellation
    that arrives together with its result, and a task that loops would then run on forever.
    For followers and tickers only: a task whose cleanup takes over a second is cancelled again
    in the middle of it.
    """
    while not task.done():
        task.cancel()
        await asyncio.wait([task], timeout=1)
    if not task.cancelled():
        task.exception()  # retrieved, so asyncio does not log it as lost


async def settle_task(future):
    """Wait for ``future`` through any cancellation of the waiter, and return its result."""
    while not future.done():
        try:
            await asyncio.shield(future)
        except asyncio.CancelledError:
            continue
    return future.result()


async def cancel_and_join(task: asyncio.Task) -> None:
    """Cancel ``task`` once and wait for its cleanup, however long and whoever cancels the waiter."""
    if not task.done() and not task.cancelling():
        task.cancel()
    await settle_task(asyncio.gather(task, return_exceptions=True))


async def gather_or_cancel(coros: Iterable[Coroutine[Any, Any, T]]) -> List[T]:
    """``asyncio.gather`` that leaves nothing running: on failure every task is cancelled and joined.

    Plain ``gather`` lets the others go on, and what one of them opens afterwards is never closed.
    """
    tasks = [asyncio.create_task(coro) for coro in coros]
    try:
        return await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            await cancel_and_join(task)
        raise


async def run_effect(fn: Callable[..., T], *args, **kwargs) -> T:
    """Run a sync effect in a worker thread without releasing its lease while the thread is alive.

    Cancelling an asyncio Future cannot stop a function already running in an executor thread. If
    the owner is cancelled, wait for that thread before propagating it: the outbox heartbeat stays
    alive and shutdown cannot release the lease while the external write is still in flight.
    """
    future = asyncio.get_running_loop().run_in_executor(None, partial(fn, *args, **kwargs))
    try:
        return await asyncio.shield(future)
    except asyncio.CancelledError:
        try:
            await future
        except Exception as error:  # noqa: BLE001 - cancellation stays the owner-visible outcome
            record_best_effort_failure(
                "core.foundation.infra.concurrency.background:run_effect", error
            )
        raise


# Long-lived workers and schedulers of this process, by name. The app registers them at startup;
# the security console shows whether they run and must not import the API app.
_workers: dict[str, Any] = {}


def register_worker(name: str, handle: Any) -> None:
    _workers[name] = handle


def worker(name: str) -> Any:
    """The handle registered under ``name``, or None."""
    return _workers.get(name)
