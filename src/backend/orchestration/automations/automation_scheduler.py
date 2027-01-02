"""Bounded dispatch of durable automation invocations."""
import asyncio
import contextlib
from datetime import timedelta

from core.foundation.infra.logging import get_logger
from core.foundation.infra.time import utc_now

logger = get_logger(__name__)
POLL_INTERVAL_SECONDS = 3
# New runs start while fewer than this many began within the window. A run that lasts longer
# is only observed from then on, so long ones cannot keep every other task from starting.
_MAX_STARTING = 8
_STARTING_WINDOW = timedelta(minutes=10)
REDIS_LOCK_PREFIX = "jx:auto:lock:"


class AutomationScheduler:
    def __init__(self):
        self._running = False
        self._task = None
        self._executions = set()
        self._leases = {}

    async def start(self):
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._poll_loop())

    async def stop(self):
        self._running = False
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        executions = list(self._executions)
        for task in executions:
            task.cancel()
        await asyncio.gather(*executions, return_exceptions=True)
        for task_id in list(self._leases):
            await self._release_lock(task_id)

    @staticmethod
    def _pending():
        from core.foundation.db.engine import SessionLocal
        from features.automation.admission import admit, candidates, starting

        with SessionLocal() as db:
            admit(db, _MAX_STARTING - starting(db, utc_now() - _STARTING_WINDOW))
            return candidates(db)

    async def _poll_loop(self):
        while self._running:
            try:
                await self._dispatch_pending()
            except Exception:
                logger.exception("automation dispatch deferred")
            await asyncio.sleep(POLL_INTERVAL_SECONDS)

    async def _dispatch_pending(self):
        for task_id in await asyncio.to_thread(self._pending):
            if not await self._acquire_lock(task_id):
                continue
            task = asyncio.create_task(self.execute_task(task_id))
            self._executions.add(task)
            task.add_done_callback(self._executions.discard)

    async def execute_task(self, task_id):
        from .automation_recovery import recover_task

        try:
            await self._leases[task_id].run(recover_task(self, task_id))
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("automation execution deferred task=%s", task_id)
        finally:
            await self._release_lock(task_id)

    async def _acquire_lock(self, task_id: str) -> bool:
        from .automation_lease import AutomationLease

        if task_id in self._leases:
            return False
        try:
            lease = AutomationLease(f"{REDIS_LOCK_PREFIX}{task_id}")
            if not await lease.acquire():
                return False
            self._leases[task_id] = lease
            return True
        except Exception as e:
            logger.warning("[scheduler] lock acquire failed for %s: %s", task_id, e)
            return False

    async def _release_lock(self, task_id: str):
        lease = self._leases.pop(task_id, None)
        if lease is None:
            return
        try:
            await lease.release()
        except Exception as e:
            logger.error("[scheduler] lock release failed for %s: %s", task_id, e)
