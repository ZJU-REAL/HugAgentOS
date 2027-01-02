"""知识库文档索引的常驻 worker。"""

from __future__ import annotations

import asyncio
import contextlib
import os
import socket
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, Optional

from core.foundation.infra.change_signal import watch
from core.foundation.infra.logging import get_logger
from features.knowledge import index_queue
from features.knowledge.constants import INDEX_QUEUE_SIGNAL

logger = get_logger(__name__)

_POLL_INTERVAL_SECONDS = float(os.getenv("KB_INDEX_POLL_INTERVAL_SECONDS", "3"))
_IDLE_BACKOFF_SECONDS = float(os.getenv("KB_INDEX_IDLE_BACKOFF_SECONDS", "10"))
# 心跳只需远密于 index_queue.STALE_AFTER（30 分钟），不必每轮轮询都写库
_HEARTBEAT_SECONDS = 60
# 多久找一次别的进程留下的僵死文档。只在启动时找不够：重启通常只要几十秒，那时
# 上个进程的心跳还没过期
_RELEASE_STALE_SECONDS = 300

def _concurrency() -> int:
    try:
        value = int(os.getenv("KB_INDEX_CONCURRENCY", "3"))
    except ValueError:
        value = 3
    return max(1, min(value, 16))

class KBIndexWorker:
    """轮询 ``kb_documents`` 索引队列并执行的后台 worker。"""

    def __init__(self) -> None:
        self.worker_id = f"{socket.gethostname()}-{uuid.uuid4().hex[:8]}"
        self.concurrency = _concurrency()
        self._task: Optional[asyncio.Task] = None
        self._stopping = asyncio.Event()
        self._pool: Optional[ThreadPoolExecutor] = None
        # 按认领令牌记，不按文档：同一篇重新排队后，新旧两次运行可能同时在这个进程里
        self._inflight: Dict[str, asyncio.Future] = {}
        self._claims: Dict[str, str] = {}
        self._slot_freed = asyncio.Event()
        self._beat_at = 0.0
        self._released_at: Optional[float] = None

    async def start(self) -> None:
        if self._task is not None:
            return
        self._stopping.clear()
        self._pool = ThreadPoolExecutor(max_workers=self.concurrency, thread_name_prefix="kb-index")
        self._task = asyncio.create_task(self._loop(), name="kb-index-worker")
        logger.info("[kb-index] 已启动 worker_id=%s 并发=%d", self.worker_id, self.concurrency)

    async def stop(self) -> None:
        self._stopping.set()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        if self._pool is not None:
            # 不等在飞的任务跑完：容器停机只有几十秒，等不到分钟级的索引。没跑完的
            # 文档直接退回队列，下个进程立刻能接手；这里没退成的，靠心跳过期回收。
            self._pool.shutdown(wait=False, cancel_futures=True)
            self._pool = None
        if self._claims:
            try:
                await asyncio.to_thread(self._release_own)
            except Exception:  # noqa: BLE001 - 停机不能卡在这里
                logger.warning("[kb-index] 退回在飞文档失败，留给僵尸回收", exc_info=True)
        logger.info("[kb-index] 已停止")

    async def _loop(self) -> None:
        queue_signal = watch(INDEX_QUEUE_SIGNAL)
        while not self._stopping.is_set():
            worked = False
            seen = queue_signal.version  # 先记下，填槽期间新入队的不会漏
            self._slot_freed.clear()
            try:
                if self._released_at is None or time.monotonic() - self._released_at >= _RELEASE_STALE_SECONDS:
                    await asyncio.to_thread(self._release_stale)
                    self._released_at = time.monotonic()
                if time.monotonic() - self._beat_at >= _HEARTBEAT_SECONDS:
                    await asyncio.to_thread(self._beat)
                    self._beat_at = time.monotonic()
                worked = await self._fill_slots()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - 轮询循环绝不能因单次异常退出
                logger.error("[kb-index] 轮询异常", exc_info=True)
            delay = _POLL_INTERVAL_SECONDS if (worked or self._inflight) else _IDLE_BACKOFF_SECONDS
            await self._wait_for_work(queue_signal, seen, delay)

    async def _wait_for_work(self, queue_signal, seen: int, delay: float) -> None:
        """等到有事可做：停机、有任务收场腾出并发位、并发位有空时有新文档入队，或到了轮询间隔。"""
        waits = [self._stopping.wait(), self._slot_freed.wait()]
        if len(self._inflight) < self.concurrency:
            waits.append(queue_signal.wait(seen))
        tasks = [asyncio.ensure_future(wait) for wait in waits]
        try:
            await asyncio.wait(tasks, timeout=delay, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _fill_slots(self) -> bool:
        claimed_any = False
        while len(self._inflight) < self.concurrency and not self._stopping.is_set():
            snapshot = await asyncio.to_thread(self._claim_one)
            if snapshot is None:
                break
            claimed_any = True
            self._spawn(snapshot)
        return claimed_any

    def _spawn(self, snapshot: dict) -> None:
        document_id, claim = snapshot["document_id"], snapshot["claim"]
        loop = asyncio.get_running_loop()
        assert self._pool is not None
        # loop 一并交给工作线程：索引链路里的图像理解要把协程投回**这个**循环执行
        # （见 asset_captions.describe_batch）。这个池是我们自己的，不是 anyio
        # 的工作线程池，线程里既没有运行中的循环、也没有回到宿主循环的通路。
        future = loop.run_in_executor(self._pool, self._run_one, snapshot, loop)
        self._inflight[claim] = future
        self._claims[claim] = document_id
        def _done(fut: asyncio.Future) -> None:
            self._inflight.pop(claim, None)
            self._claims.pop(claim, None)
            self._slot_freed.set()
            exc = None
            with contextlib.suppress(asyncio.CancelledError):
                exc = fut.exception()
            if exc is not None:
                logger.error("[kb-index] 文档 %s 索引线程异常", document_id, exc_info=exc)
        future.add_done_callback(_done)

    def _release_stale(self) -> None:
        from core.foundation.db.engine import SessionLocal
        with SessionLocal() as db:
            released = index_queue.release_stale(db)
        if released:
            logger.info("[kb-index] 回收了 %d 篇僵死文档，已重新排队", released)

    def _release_own(self) -> None:
        from core.foundation.db.engine import SessionLocal
        with SessionLocal() as db:
            released = index_queue.release_claims(db, dict(self._claims))
        logger.info("[kb-index] 停机，%d 篇没跑完的文档已退回队列", released)

    def _beat(self) -> None:
        if not self._claims:
            return
        from core.foundation.db.engine import SessionLocal
        with SessionLocal() as db:
            index_queue.heartbeat(db, dict(self._claims))

    def _claim_one(self) -> Optional[dict]:
        from core.foundation.db.engine import SessionLocal
        with SessionLocal() as db:
            return index_queue.claim_next(db, self.worker_id)

    def _run_one(self, snapshot: dict, loop: "asyncio.AbstractEventLoop | None" = None) -> None:
        from core.foundation.db.engine import SessionLocal
        from core.workspace.files.storage import get_storage
        from features.knowledge import processing
        document_id, claim = snapshot["document_id"], snapshot["claim"]
        try:
            try:
                file_bytes = get_storage().download_bytes(snapshot["storage_key"])
            except Exception as exc:  # noqa: BLE001 - 取不回原文按一次失败计
                with SessionLocal() as db:
                    index_queue.give_up_or_requeue(
                        db, document_id, claim, f"读取原文失败: {type(exc).__name__}: {exc}"
                    )
                return
            logger.info("[kb-index] 开始索引 %s（第 %d 次尝试，%d 字节）", document_id, snapshot.get("attempt", 1), len(file_bytes),)
            try:
                processing.vectorise_document_background(
                    document_id=document_id,
                    claim=claim,
                    kb_id=snapshot["kb_id"],
                    user_id=snapshot["user_id"],
                    title=snapshot["title"],
                    file_bytes=file_bytes,
                    mime_type=snapshot["mime_type"],
                    chunk_method=snapshot["chunk_method"],
                    indexing_config=snapshot.get("indexing_config"),
                    index_modes=snapshot.get("index_modes"),
                    loop=loop,
                )
            except index_queue.IndexClaimLost:
                raise
            except Exception as exc:  # noqa: BLE001 - 任何失败都要给文档一个结果
                logger.error("[kb-index] 文档 %s 索引失败: %s", document_id, exc, exc_info=True)
                settle = index_queue.give_up_or_requeue if processing.is_transient(exc) else index_queue.fail
                with SessionLocal() as db:
                    settle(db, document_id, claim, processing.describe_failure(exc))
        except index_queue.IndexClaimLost:
            logger.info("[kb-index] 文档 %s 已重新排队、被删除或由别处接手，放弃这次运行", document_id)
