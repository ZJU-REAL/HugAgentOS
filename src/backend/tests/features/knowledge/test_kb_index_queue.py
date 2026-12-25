"""知识库文档索引队列：认领必须互斥，持有者死了必须能回收重排。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from features.knowledge.models import KBDocument, KBSpace
from core.db.models import UserShadow
from features.knowledge import index_queue
from tests.features.knowledge.kb_vector_support import kb_document

KB_ID = "kb_idxtest"
USER_ID = "u_idxtest"


@pytest.fixture
def db(db_session):
    session = db_session
    session.add(UserShadow(user_id=USER_ID, username="idx-tester"))
    session.add(KBSpace(kb_id=KB_ID, user_id=USER_ID, name="测试库", visibility="private"))
    session.commit()
    return session


def _add_doc(db, document_id: str, *, status: str = "processing", extra=None) -> KBDocument:
    doc = kb_document(document_id, kb_id=KB_ID, status=status)
    doc.extra_data = extra or {}
    db.add(doc)
    db.commit()
    return doc


def _doc_a(db) -> KBDocument:
    return db.query(KBDocument).filter(KBDocument.document_id == "doc_a").one()


def test_enqueue_persists_params_for_a_later_process(db):
    """索引参数必须落库——认领它的可能是重启后的下一个进程，拿不到请求上下文。"""
    doc = _add_doc(db, "doc_a", status="completed")
    index_queue.enqueue(
        db,
        doc,
        user_id=USER_ID,
        chunk_method="structured",
        indexing_config={"parent_chunk_size": 512},
        index_modes=["rag", "wiki"],
    )

    snapshot = index_queue.claim_next(db, "worker-1")
    assert snapshot is not None
    assert snapshot["user_id"] == USER_ID
    assert snapshot["chunk_method"] == "structured"
    assert snapshot["indexing_config"] == {"parent_chunk_size": 512}
    assert snapshot["index_modes"] == ["rag", "wiki"]
    assert snapshot["storage_key"] == "doc_a"


def test_claim_is_exclusive(db):
    """同一篇文档只能被认领一次，否则会重复索引、写出重复分块。"""
    _add_doc(db, "doc_a")

    first = index_queue.claim_next(db, "worker-1")
    second = index_queue.claim_next(db, "worker-2")

    assert first is not None and first["document_id"] == "doc_a"
    assert second is None  # 队列里没有别的可认领的了

    doc = _doc_a(db)
    assert doc.indexing_status == index_queue.STATUS_RUNNING
    assert doc.extra_data["indexing_claimed_by"] == "worker-1"




def test_dead_holder_is_recovered_and_requeued(db):
    """心跳还在的任务不能被抢走；持有者进程没了，文档必须回到队列（线上事故：永远停在索引中）。"""
    _add_doc(db, "doc_a")
    index_queue.claim_next(db, "worker-dead")
    stale = datetime.now(timezone.utc) - index_queue.STALE_AFTER - timedelta(minutes=1)

    def stop_beating():
        doc = _doc_a(db)
        doc.extra_data = {**doc.extra_data, "indexing_heartbeat": stale.isoformat()}
        db.commit()

    stop_beating()
    index_queue.heartbeat(db, ["doc_a"])
    db.expire_all()
    assert index_queue.release_stale(db) == 0
    assert index_queue.claim_next(db, "worker-new") is None

    stop_beating()
    assert index_queue.release_stale(db) == 1
    assert _doc_a(db).indexing_status == index_queue.STATUS_QUEUED

    revived = index_queue.claim_next(db, "worker-new")
    assert revived is not None
    assert revived["attempt"] == 2  # 第二次尝试




def test_retries_then_gives_up_with_a_visible_reason(db):
    """反复失败的文档最终要落 failed 并带上原因，不能无限占着并发位。"""
    _add_doc(db, "doc_a")

    for _ in range(index_queue.MAX_ATTEMPTS):
        assert index_queue.claim_next(db, "w") is not None
        index_queue.give_up_or_requeue(db, "doc_a", "boom")

    doc = _doc_a(db)
    assert doc.indexing_status == index_queue.STATUS_FAILED
    assert "boom" in doc.extra_data["indexing_error"]
    # 认领痕迹要清干净，免得下次重排时被僵尸回收逻辑误读
    assert "indexing_claimed_by" not in doc.extra_data


def test_deleted_documents_are_never_claimed(db):
    doc = _add_doc(db, "doc_a")
    doc.deleted_at = datetime.now(timezone.utc)
    db.commit()

    assert index_queue.claim_next(db, "w") is None


def test_pending_document_ids_covers_both_queued_and_running(db):
    _add_doc(db, "doc_a")
    _add_doc(db, "doc_b")
    _add_doc(db, "doc_done", status="completed")
    index_queue.claim_next(db, "w")  # doc_a → indexing

    assert sorted(index_queue.pending_document_ids(db, KB_ID)) == ["doc_a", "doc_b"]


def test_claim_stops_after_the_attempt_ceiling(db):
    """反复把 worker 带走的文档（解析时 OOM 之类）走不到失败分支，上限必须在认领侧兜住。"""
    _add_doc(db, "doc_a", extra={"indexing_attempt": index_queue.MAX_ATTEMPTS})

    assert index_queue.claim_next(db, "w") is None
    doc = _doc_a(db)
    assert doc.indexing_status == index_queue.STATUS_FAILED
    assert "停止重试" in doc.extra_data["indexing_error"]




def test_a_spent_document_does_not_hide_the_ones_behind_it(db):
    _add_doc(db, "doc_a", extra={"indexing_attempt": index_queue.MAX_ATTEMPTS})
    _add_doc(db, "doc_b")

    assert index_queue.claim_next(db, "w")["document_id"] == "doc_b"
    assert _doc_a(db).indexing_status == index_queue.STATUS_FAILED


def test_heartbeat_does_not_overwrite_a_document_that_just_failed(db):
    """心跳读到旧内容之后任务收场：失败原因必须留下，前端靠它告诉用户怎么办。"""
    from sqlalchemy import event
    from sqlalchemy.orm import Session

    _add_doc(db, "doc_a")
    index_queue.claim_next(db, "w")
    engine = db.get_bind()
    db.commit()
    settled = []

    def settle_between_read_and_write(_conn, _cur, statement, *_rest):
        if settled or not statement.lstrip().startswith("UPDATE"):
            return
        settled.append(True)
        with Session(engine) as other:
            doc = _doc_a(other)
            doc.extra_data = {**doc.extra_data, "indexing_attempt": index_queue.MAX_ATTEMPTS}
            index_queue.give_up_or_requeue(other, "doc_a", "boom")

    event.listen(engine, "before_cursor_execute", settle_between_read_and_write)
    try:
        index_queue.heartbeat(db, ["doc_a"])
    finally:
        event.remove(engine, "before_cursor_execute", settle_between_read_and_write)
    db.expire_all()
    assert settled and _doc_a(db).extra_data["indexing_error"] == "boom"
    assert "indexing_heartbeat" not in _doc_a(db).extra_data
