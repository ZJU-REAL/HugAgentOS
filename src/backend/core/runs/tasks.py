"""The run workers of this process, keyed by durable run identity."""

from __future__ import annotations

import asyncio
import contextvars
from dataclasses import dataclass, field
from typing import Any, Coroutine, Dict, Optional

from core.foundation.infra.concurrency.background import spawn
from core.foundation.infra.logging import get_logger, run_id_var
from core.foundation.observability.request_links import current_request_trace, link_request

logger = get_logger(__name__)


@dataclass
class TasksState:
    active_runs: Dict[str, asyncio.Task] = field(default_factory=dict)


_STATE = TasksState()


def process_state() -> TasksState:
    return _STATE


def local_worker(run_id: str) -> Optional[asyncio.Task]:
    """This process's worker of the run while it still works, else None."""
    task = _STATE.active_runs.get(run_id)
    return task if task is not None and not task.done() else None


def has_local_runs() -> bool:
    """这个进程手上有没有正在跑的 run。

    用来在查库之前便宜地排掉"本进程什么都没在跑"的情况 —— 谁在跑哪个 run 只有进程自己
    知道（``active_runs`` 是进程内的），而有些判断必须落到具体进程上：确认条的 pending
    与前端信号队列都活在进程里，只有执行这个 run 的进程弹得出来。
    """
    return bool(_STATE.active_runs)


def register_run_task(run_id: str, coro: Coroutine[Any, Any, None], *, name: str) -> None:
    """Spawn the worker coroutine, register it, drop it again when it ends.

    The task runs with ``run_id`` bound for logging. The request that started it is linked
    off the run's path, so the link never delays the first model call.
    """
    active = _STATE.active_runs
    if local_worker(run_id) is not None:
        coro.close()
        return
    context = contextvars.copy_context()
    context.run(run_id_var.set, run_id)
    task = asyncio.create_task(coro, name=name, context=context)
    if current_request_trace():
        spawn(link_request(run_id, "start"), name=f"run_request_link:{run_id}")
    active[run_id] = task

    def finished(worker):
        if active.get(run_id) is worker:
            active.pop(run_id, None)
        if not worker.cancelled() and worker.exception() is not None:
            logger.error(
                "run_worker_unhandled_error",
                run_id=run_id,
                error=str(worker.exception()),
                exc_info=worker.exception(),
            )

    task.add_done_callback(finished)
