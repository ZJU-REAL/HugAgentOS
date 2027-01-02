"""索引 worker 把队列快照兑现成一次真正的索引调用。"""

from __future__ import annotations

import asyncio
import threading
import time

import pytest
import requests
from features.knowledge import index_queue, index_worker
from features.knowledge.index_worker import KBIndexWorker, _concurrency
from features.knowledge.models import KBDocument
from features.knowledge.vector_client import VectorStoreUnavailableError
from tests.features.knowledge.kb_vector_support import kb_document


class _FakeStorage:
    def __init__(self, payload: bytes | None = None, boom: Exception | None = None):
        self.payload = payload
        self.boom = boom
        self.asked_for: list[str] = []

    def download_bytes(self, key: str) -> bytes:
        self.asked_for.append(key)
        if self.boom is not None:
            raise self.boom
        assert self.payload is not None
        return self.payload


@pytest.fixture
def snapshot():
    return {
        "document_id": "doc_a",
        "claim": "claim-a",
        "kb_id": "kb_a",
        "title": "标题",
        "mime_type": "text/markdown",
        "storage_key": "kb_documents/doc_a.md",
        "attempt": 1,
        "user_id": "u_a",
        "chunk_method": "laws",
        "indexing_config": {"parent_chunk_size": 512},
        "index_modes": ["rag"],
    }


def test_run_one_fetches_source_from_storage_and_passes_params_through(
    monkeypatch, snapshot
):
    storage = _FakeStorage(payload=b"hello world")
    monkeypatch.setattr('core.workspace.files.storage.get_storage', lambda: storage)

    seen = {}
    monkeypatch.setattr(
        'features.knowledge.processing.vectorise_document_background',
        lambda **kwargs: seen.update(kwargs),
    )

    KBIndexWorker()._run_one(snapshot)

    # 原文是 worker 现取的，不是跟着任务在内存里排队等来的
    assert storage.asked_for == ["kb_documents/doc_a.md"]
    assert seen["file_bytes"] == b"hello world"
    # 入队时存下的参数必须原样兑现，否则重启续跑会用错分块方式
    assert seen["chunk_method"] == "laws"
    assert seen["indexing_config"] == {"parent_chunk_size": 512}
    assert seen["index_modes"] == ["rag"]
    assert seen["user_id"] == "u_a"
    assert seen["document_id"] == "doc_a"


def test_run_one_settles_the_document_when_the_source_cannot_be_read(
    monkeypatch, snapshot
):
    """取不回原文不能把任务默默丢掉——那正是文档永远停在「索引中」的老毛病。"""
    monkeypatch.setattr(
        'core.workspace.files.storage.get_storage', lambda: _FakeStorage(boom=OSError("gone"))
    )
    monkeypatch.setattr(
        'features.knowledge.processing.vectorise_document_background',
        lambda **kwargs: pytest.fail("原文都没取到，不该进索引"),
    )

    settled = {}
    monkeypatch.setattr(
        'features.knowledge.index_queue.give_up_or_requeue',
        lambda db, document_id, claim, error: settled.update(id=document_id, claim=claim, error=error),
    )

    KBIndexWorker()._run_one(snapshot)

    assert (settled["id"], settled["claim"]) == ("doc_a", "claim-a")
    assert "读取原文失败" in settled["error"]


def test_concurrency_is_bounded(monkeypatch):
    """并发要有上限：索引里最重的是 embedding 与逐块 LLM 调用，开太大会把向量服务
    和 DB 连接池一起顶穿（历史上 39 篇并发直接打出 QueuePool 超时）。"""
    monkeypatch.setenv("KB_INDEX_CONCURRENCY", "999")
    assert _concurrency() == 16
    monkeypatch.setenv("KB_INDEX_CONCURRENCY", "0")
    assert _concurrency() == 1
    monkeypatch.setenv("KB_INDEX_CONCURRENCY", "不是数字")
    assert _concurrency() == 3


async def _until(condition, seconds: float = 3.0) -> None:
    async with asyncio.timeout(seconds):
        while not condition():
            await asyncio.sleep(0.01)


async def test_worker_moves_on_without_waiting_for_the_next_poll(monkeypatch, memory_sessions):
    """腾出并发位、有新文档入队，都要立刻接着干；轮询间隔只是兜底。"""
    monkeypatch.setattr(index_worker, "_POLL_INTERVAL_SECONDS", 60)
    monkeypatch.setattr(index_worker, "_IDLE_BACKOFF_SECONDS", 60)
    monkeypatch.setenv("KB_INDEX_CONCURRENCY", "2")
    running, peak, finished = set(), [], []

    def run_one(_self, snapshot, _loop=None):
        running.add(snapshot["document_id"])
        peak.append(len(running))
        time.sleep(0.02)
        running.discard(snapshot["document_id"])
        with memory_sessions() as db:
            index_queue.complete(db, snapshot["document_id"], snapshot["claim"])
        finished.append(snapshot["document_id"])

    monkeypatch.setattr(KBIndexWorker, "_run_one", run_one)

    def upload(document_id):
        with memory_sessions() as db:
            db.add(kb_document(document_id, kb_id="kb_w", status="uploaded"))
            db.flush()
            index_queue.enqueue(db, db.get(KBDocument, document_id), user_id="u", chunk_method="semantic")

    for index in range(5):
        upload(f"d{index}")
    worker = KBIndexWorker()
    await worker.start()
    try:
        await _until(lambda: len(finished) == 5)
        await asyncio.sleep(0.1)  # 队列清空，worker 进入长等待
        await asyncio.to_thread(upload, "late")
        await _until(lambda: "late" in finished)
    finally:
        await worker.stop()
    assert max(peak) <= 2


@pytest.mark.parametrize("error, status", [
    (requests.ConnectionError("embedding service is restarting"), "processing"),
    (VectorStoreUnavailableError(), "processing"),
    (ValueError("broken file"), "failed"),
])
def test_only_a_passing_outage_is_retried(monkeypatch, memory_sessions, error, status):
    with memory_sessions() as db:
        db.add(kb_document("doc_a", kb_id="kb_w", status="processing"))
        db.commit()
        snapshot = index_queue.claim_next(db, "w")
    monkeypatch.setattr('core.workspace.files.storage.get_storage', lambda: _FakeStorage(payload=b"x"))

    def boom(**_kwargs):
        raise error

    monkeypatch.setattr('features.knowledge.processing.vectorise_document_background', boom)
    KBIndexWorker()._run_one(snapshot)
    with memory_sessions() as db:
        doc = db.get(KBDocument, "doc_a")
        assert doc.indexing_status == status
        assert ("indexing_error" in doc.extra_data) is (status == "failed")


async def test_stopping_hands_running_documents_to_the_next_process(monkeypatch, memory_sessions):
    """重启只要几十秒，心跳要 30 分钟才过期：停机时不退回，文档就一直停在「解析中」。"""
    release = threading.Event()
    monkeypatch.setattr(KBIndexWorker, "_run_one", lambda *_a: release.wait(5))
    with memory_sessions() as db:
        db.add(kb_document("doc_a", kb_id="kb_w", status="processing"))
        db.commit()
    worker = KBIndexWorker()
    await worker.start()
    try:
        await _until(lambda: worker._inflight)
        await worker.stop()
        with memory_sessions() as db:
            assert index_queue.claim_next(db, "next-process") is not None
    finally:
        release.set()


async def test_stale_documents_are_looked_for_again_after_startup(monkeypatch, memory_sessions):
    monkeypatch.setattr(index_worker, "_IDLE_BACKOFF_SECONDS", 0.01)
    monkeypatch.setattr(index_worker, "_RELEASE_STALE_SECONDS", 0)
    rounds = []
    monkeypatch.setattr(KBIndexWorker, "_release_stale", lambda _self: rounds.append(1))
    worker = KBIndexWorker()
    await worker.start()
    try:
        await _until(lambda: len(rounds) >= 3)
    finally:
        await worker.stop()
