"""Preserve event-loop ownership and request context across execution threads."""

from __future__ import annotations

import asyncio
import contextvars
import functools
from typing import Any, Awaitable, Callable, Optional


def on_service_loop(method: Callable[..., Any]) -> Callable[..., Any]:
    """把碰 SDK / 池 / httpx 的入口钉在 provider 的服务事件循环上执行。

    provider 是进程级单例，服务循环由启动时的 ``warmup()`` 锚定；工作线程里的临时循环、脚本
    和测试也可能调用它。opensandbox SDK 对象、``JupyterUserPool`` 的 ``asyncio.Lock`` 和共享的
    httpx client 都在首次使用时绑定当时的循环，换个循环碰就抛 ``is bound to a different event
    loop``，临时循环关闭后主循环再用则是 ``Event loop is closed``。

    事故形态：这些异常被判成"沙箱坏了"，下次 acquire 重建一个全新空沙箱，``/workspace`` 下的
    文件随之消失；保活 renew 同样失败，沙箱到期被回收，于是不断重建（生产上一次会话重建过
    44 个）。按循环分桶的锁（``_get_session_lock``）救不了 SDK 对象和池，它们必须始终由同一个
    循环来碰，所以跨循环调用一律转发回服务循环。

    转发只让调用方在自己的循环上 ``await``，不会死锁；唯一会死锁的写法是服务循环同步阻塞
    （``join()`` / ``future.result()``）在发起转发的线程上，不要那样做。
    """

    @functools.wraps(method)
    async def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
        loop = self._service_loop
        if loop is not None and loop.is_closed():
            raise RuntimeError("OpenSandbox service event loop is closed")
        return await run_on_loop(loop, lambda: method(self, *args, **kwargs))

    return wrapper


async def run_on_loop(
    loop: Optional[asyncio.AbstractEventLoop], action: Callable[[], Awaitable[Any]]
) -> Any:
    """Await ``action()`` on ``loop``, or right here when that is the running loop or None."""
    if loop is None or loop is asyncio.get_running_loop():
        return await action()
    return await _forward_to_loop(loop, action())


async def _forward_to_loop(loop: asyncio.AbstractEventLoop, coro: Any) -> Any:
    """在 ``loop`` 上跑 ``coro``，并在调用方循环里等它。

    走 ``call_soon_threadsafe`` + ``loop.create_task(..., context=...)`` 而不是
    ``run_coroutine_threadsafe``，是为了把调用方的 ContextVar 快照一起带过去
    （``user_id_var`` 等），否则转发之后会丢掉请求级上下文。
    """
    ctx = contextvars.copy_context()
    bridge: asyncio.Future = asyncio.get_running_loop().create_future()

    def _settle(task: asyncio.Task) -> None:
        def _apply() -> None:
            if bridge.done():
                return
            if task.cancelled():
                bridge.cancel()
                return
            exc = task.exception()
            if exc is not None:
                bridge.set_exception(exc)
            else:
                bridge.set_result(task.result())

        bridge.get_loop().call_soon_threadsafe(_apply)

    def _schedule() -> None:
        try:
            loop.create_task(coro, context=ctx).add_done_callback(_settle)
        except BaseException as exc:  # noqa: BLE001 — 服务循环恰好在关停
            coro.close()
            bridge.get_loop().call_soon_threadsafe(bridge.set_exception, exc)

    try:
        loop.call_soon_threadsafe(_schedule)
    except RuntimeError:
        coro.close()
        raise
    return await bridge
