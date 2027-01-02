"""Wiki jobs: what a failed, interrupted or over-budget batch leaves for the same knowledge base."""
from __future__ import annotations

import pytest

from core.foundation.infra.time import utc_now
from features.knowledge.api import kb_operations as ops
from features.knowledge.models import KBChunk, KBDocument, KBSpace, KBWikiJob, KBWikiPage
from features.knowledge.wiki import jobs as job_queue
from features.knowledge.wiki import local_provider, pipeline
from features.knowledge.wiki import worker as wiki_worker
from features.knowledge.wiki.pipeline import IngestResult
from tests.features.knowledge.kb_vector_support import kb_document
from tests.features.knowledge.kb_wiki_support import DOC_ID, KB_ID, run_test_ingest


@pytest.fixture
def run_worker(wiki_db, monkeypatch):
    session, factory = wiki_db
    monkeypatch.setattr("core.foundation.db.engine.SessionLocal", factory)
    monkeypatch.setattr(wiki_worker, "wiki_model_configured", lambda: True)

    def run(ingest):
        monkeypatch.setattr(wiki_worker, "run_ingest", ingest)
        assert wiki_worker.WikiIngestWorker()._run_one()
        session.expire_all()

    return run


def _statuses(session):
    return [job.status for job in session.query(KBWikiJob).filter_by(job_type="ingest").order_by(KBWikiJob.created_at)]


def test_a_failed_batch_returns_every_job_it_merged(wiki_db, run_worker):
    session, _ = wiki_db
    for name in ("a", "b", "c"):
        job_queue.enqueue_ingest(session, KB_ID, [name])

    def boom(*_a, **_k):
        raise RuntimeError("model down")

    run_worker(boom)
    assert _statuses(session) == ["pending"] * 3
    assert job_queue.claim_next_job(session, "w") is not None


def test_an_interrupted_job_stops_after_its_attempts(wiki_db):
    """把进程带走的作业走不到失败分支，不设上限就会每次重启再来一遍。"""
    session, _ = wiki_db
    job_queue.enqueue_ingest(session, KB_ID, ["a"])
    for _ in range(3):
        job = job_queue.claim_next_job(session, "w")
        job.heartbeat_at = utc_now() - job_queue.STALE_AFTER * 2
        session.commit()
    assert job_queue.claim_next_job(session, "w") is None
    assert _statuses(session) == ["failed"]


def test_running_out_of_calls_is_reported_until_the_documents_are_done(wiki_db, run_worker):
    session, _ = wiki_db
    job_queue.enqueue_ingest(session, KB_ID, ["a"])
    run_worker(lambda *_a, **_k: IngestResult(documents=1, quota_exceeded=True))
    assert "上限" in job_queue.kb_job_summary(session, KB_ID)["last_error"]
    for documents, resolved in ((["other"], False), (["a"], True)):
        job_queue.enqueue_ingest(session, KB_ID, documents)
        run_worker(lambda *_a, **_k: IngestResult(documents=1))
        assert (job_queue.kb_job_summary(session, KB_ID)["last_error"] is None) is resolved


def test_a_rebuild_is_split_into_batches(wiki_db, monkeypatch):
    session, _ = wiki_db
    monkeypatch.setattr("features.knowledge.wiki_router.local_wiki_enabled", lambda _kb: True)
    session.add_all([kb_document(f"d{i:02}", kb_id=KB_ID) for i in range(11)])
    session.commit()
    assert ops.enqueue_wiki_rebuild_response(session, kb_id=KB_ID)["data"]["documents"] == 12
    sizes = [len(job.payload["document_ids"]) for job in session.query(KBWikiJob)]
    assert sorted(sizes) == [2, 5, 5]
    first = job_queue.claim_next_job(session, "w")
    room = 5 - len(first.payload["document_ids"])
    # 合批按文档数算，不会又把整库合回一个作业
    assert job_queue.claim_sibling_ingest_jobs(session, "w", KB_ID, limit=room) == []


def test_progress_is_written_for_the_whole_batch_and_not_per_call(wiki_db, run_worker, monkeypatch):
    session, _ = wiki_db
    for name in ("a", "b"):
        job_queue.enqueue_ingest(session, KB_ID, [name])
    beats = []
    real = job_queue.heartbeat
    monkeypatch.setattr(job_queue, "heartbeat", lambda db, ids, progress=None: beats.append(list(ids)) or real(db, ids, progress))

    def ingest(*_a, progress, **_k):
        for done in range(101):
            progress("抽取实体与引文", done, 100)
        return IngestResult(documents=2)

    run_worker(ingest)
    assert len(beats) == 2 and all(len(ids) == 2 for ids in beats)


def test_a_deleted_document_leaves_the_wiki_even_if_its_chunks_remain(wiki_db, stub_llm, monkeypatch):
    """多来源的页面要摘掉已删文档的引用；摘除之前，也不能再给出它的原文。"""
    session, factory = wiki_db
    run_test_ingest(session, monkeypatch=monkeypatch, Session=factory)
    session.add(kb_document("other", kb_id=KB_ID))
    session.flush()
    session.add(KBChunk(chunk_id="other-c", kb_id=KB_ID, document_id="other", chunk_index=0, content="另一篇"))
    page = session.query(KBWikiPage).filter_by(slug="entity/acme").one()
    page.source_refs, page.chunk_refs = [DOC_ID, "other"], ["chunk-0", "other-c"]
    session.get(KBDocument, DOC_ID).deleted_at = utc_now()
    session.commit()
    shown = local_provider.wiki_source_chunks(KB_ID, "entity/acme")["chunks"]
    assert [chunk["chunk_id"] for chunk in shown] == ["other-c"]
    pipeline.run_retract(session, KB_ID, [DOC_ID])
    session.refresh(page)
    assert (page.source_refs, page.chunk_refs) == (["other"], ["other-c"])


def test_no_transaction_stays_open_while_the_model_answers(wiki_db, stub_llm, monkeypatch):
    from features.knowledge.wiki import dedup, finalize, taxonomy

    session, _ = wiki_db
    run_test_ingest(session)
    open_during = []

    def watched(module, name):
        real = getattr(module, name)

        def call(**kwargs):
            open_during.append((kwargs.get("purpose"), session.in_transaction()))
            return real(**kwargs)

        monkeypatch.setattr(module, name, call)

    watched(dedup, "call_llm_json")
    watched(taxonomy, "call_llm_json")
    watched(finalize, "call_llm")
    session.query(KBWikiPage).filter_by(slug="entity/acme").update({"slug": "entity/acme-old", "folder_id": ""})
    session.commit()
    run_test_ingest(session, finalize=True)
    assert {purpose for purpose, _ in open_during} == {"去重判定", "目录规划", "索引导语"}
    assert not any(is_open for _, is_open in open_during)


def test_lists_do_not_read_page_bodies(wiki_db, stub_llm, monkeypatch):
    from sqlalchemy import event

    session, factory = wiki_db
    run_test_ingest(session, finalize=True, monkeypatch=monkeypatch, Session=factory)
    statements = []
    event.listen(session.get_bind(), "before_cursor_execute", lambda _c, _u, sql, *_r: statements.append(sql))
    local_provider.wiki_list_pages(KB_ID)
    local_provider.wiki_search(KB_ID, "示例")
    local_provider.wiki_index(KB_ID)
    by_slug = "kb_wiki_pages.slug = ?"  # the index page itself, read whole once
    selected = [sql.split("FROM")[0] for sql in statements if "kb_wiki_pages" in sql and by_slug not in sql]
    assert selected and not any("kb_wiki_pages.content" in columns for columns in selected)


def test_a_removed_folder_or_page_name_can_be_used_again_on_sqlite(wiki_db):
    session, _ = wiki_db
    for deleted in (utc_now(), None):
        session.add(KBWikiPage(page_id=f"p-{deleted}"[:20], kb_id=KB_ID, slug="entity/x", deleted_at=deleted))
        session.commit()
    assert session.query(KBSpace).count() == 1
