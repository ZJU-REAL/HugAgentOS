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
from typing import Any, Coroutine, Set

from core.infra.logging import get_logger

logger = get_logger(__name__)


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
    tasks: Set[asyncio.Task] = field(default_factory=lambda: set())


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
