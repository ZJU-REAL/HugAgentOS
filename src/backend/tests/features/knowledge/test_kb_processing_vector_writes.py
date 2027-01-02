"""Document indexing writes its vectors in few round trips and never upserts fresh rows."""
from __future__ import annotations

import threading
import time

import pytest

from core.foundation.infra.time import utc_now
from core.models.retrieval import embedding as vector_embedding
from features.knowledge import (
    enrichment,
    index_queue,
    kb_assets,
    kb_parser,
    processing,
    vector_client,
    vector_indexing,
)
from features.knowledge.models import KBChunk, KBDocument
from features.knowledge.parser_types import ChildChunk, ParentChunk
from tests.features.knowledge.kb_vector_support import kb_document


@pytest.fixture
def run(monkeypatch, memory_sessions):
    parents = [
        ParentChunk(f"p{i}", f"parent {i}", [ChildChunk(f"p{i}_{j}", f"child {i}.{j}", j) for j in range(2)])
        for i in range(3)
    ]
    monkeypatch.setattr(kb_parser, "parse_and_chunk_rich", lambda *a, **k: (parents, []))
    monkeypatch.setattr(kb_assets, "multimodal_indexing_enabled", lambda cfg: False)
    monkeypatch.setattr(processing, "persist_document_assets", lambda **k: [])
    monkeypatch.setattr(vector_client, "get_or_create_collection", lambda **k: None)
    monkeypatch.setattr(
        enrichment, "generate_questions_llm", lambda content, n: [f"{content}?{k}" for k in range(n)]
    )

    log: dict = {"embed": [], "deleted": [], "inserted": [], "removed": []}

    def embed(texts):
        log["embed"].append(list(texts))
        return [[float(len(t))] for t in texts]

    monkeypatch.setattr(vector_embedding, "embed_batch", embed)
    monkeypatch.setattr(
        vector_indexing, "delete_document_vectors", lambda d, kb_id=None: log["deleted"].append((d, kb_id))
    )
    monkeypatch.setattr(vector_indexing, "insert_rows", lambda rows: log["inserted"].append(list(rows)))
    monkeypatch.setattr(
        vector_indexing, "upsert_question_rows",
        lambda *a, **k: pytest.fail("questions must be written for the whole document at once"),
    )
    monkeypatch.setattr(vector_indexing, "delete_rows", lambda ids, kb_id=None: log["removed"].extend(ids))
    with memory_sessions() as db:
        db.add(kb_document("doc1", kb_id="kb1", status="processing"))
        db.commit()

    def _claim():
        with memory_sessions() as db:
            index_queue.enqueue(db, db.get(KBDocument, "doc1"), user_id="u1", chunk_method="semantic")
            return index_queue.claim_next(db, "w")["claim"]

    def _run(questions: int, claim=None):
        processing.vectorise_document_background(
            document_id="doc1", claim=claim or _claim(), kb_id="kb1", user_id="u1", title="T", file_bytes=b"x",
            mime_type="text/plain", chunk_method="semantic",
            indexing_config={"auto_questions_count": questions}, index_modes=["rag"],
        )
        return log

    _run.claim, _run.log, _run.sessions, _run.parents = _claim, log, memory_sessions, parents
    return _run


def test_old_rows_are_cleared_then_chunks_and_questions_inserted_once_per_document(run):
    log = run(questions=2)

    with run.sessions() as db:
        assert db.get(KBDocument, "doc1").indexing_status == "completed"
    assert log["deleted"] == [("doc1", "kb1")]
    assert len(log["inserted"]) == 2
    assert [r["chunk_id"] for r in log["inserted"][0]] == [f"p{i}_{j}" for i in range(3) for j in range(2)]
    # one embed call for the child chunks, one for every question of the document
    assert len(log["embed"]) == 2
    assert log["embed"][1] == [f"parent {i}?{k}" for i in range(3) for k in range(2)]
    question_rows = log["inserted"][1]
    assert [(r["chunk_id"], r["parent_chunk_id"], r["chunk_index"]) for r in question_rows] == [
        (f"q_p{i}_{k}", f"p{i}", i) for i in range(3) for k in range(2)
    ]
    assert all(r["dense_embedding"] == [float(len(r["content"]))] for r in question_rows)


def _chunk_ids(run):
    with run.sessions() as db:
        return sorted(chunk_id for (chunk_id,) in db.query(KBChunk.chunk_id))


def test_indexing_again_replaces_the_chunks(run):
    """崩溃后重跑、重新索引都会再写一遍；分块 id 每次随机，只加不删就会留下两份。"""
    run(questions=0)
    for index, parent in enumerate(run.parents):
        parent.parent_id = f"again{index}"
    run(questions=0)
    assert _chunk_ids(run) == ["again0", "again1", "again2"]


def test_a_run_overtaken_by_a_reindex_writes_nothing(run):
    old = run.claim()
    run.claim()  # 索引途中点了「重新解析」
    with pytest.raises(index_queue.IndexClaimLost):
        run(questions=0, claim=old)
    assert _chunk_ids(run) == [] and run.log["inserted"] == []


def test_rows_written_while_the_document_was_deleted_are_taken_back(run, monkeypatch):
    def insert_then_delete(rows):
        run.log["inserted"].append(list(rows))
        with run.sessions() as db:
            db.get(KBDocument, "doc1").deleted_at = utc_now()
            db.commit()

    monkeypatch.setattr(vector_indexing, "insert_rows", insert_then_delete)
    with pytest.raises(index_queue.IndexClaimLost):
        run(questions=0)
    assert run.log["removed"] == [row["chunk_id"] for row in run.log["inserted"][0]]


def test_enrichment_runs_in_parallel_but_bounded_and_keeps_chunk_order(monkeypatch):
    lock, live, peak = threading.Lock(), [0], [0]

    def answer(kind):
        def produce(content, count):
            with lock:
                live[0] += 1
                peak[0] = max(peak[0], live[0])
            time.sleep(0.02 if content == "c0" else 0.005)  # the first chunk answers last
            with lock:
                live[0] -= 1
            return [f"{kind}:{content}:{k}" for k in range(count)]
        return produce

    monkeypatch.setattr(enrichment, "extract_keywords_llm", answer("k"))
    monkeypatch.setattr(enrichment, "generate_questions_llm", answer("q"))
    contents = [f"c{i}" for i in range(12)]
    tags, questions = enrichment.enrich_chunks(contents, keywords=2, questions=1)
    assert tags == [[f"k:{c}:0", f"k:{c}:1"] for c in contents]
    assert questions == [[f"q:{c}:0"] for c in contents]
    assert 1 < peak[0] <= 4
    assert enrichment.enrich_chunks(["a", "b"], keywords=0, questions=0) == ([[], []], [[], []])


def test_a_rate_limited_enrichment_call_is_retried(monkeypatch):
    import requests

    from core.models.completions import endpoint as completions

    class Reply:
        def __init__(self, status_code):
            self.status_code = status_code

        def raise_for_status(self):
            if self.status_code >= 400:
                raise requests.HTTPError(str(self.status_code))

        def json(self):
            return {}

    replies = [Reply(429), Reply(200)]
    monkeypatch.setattr(enrichment.time, "sleep", lambda _s: None)
    monkeypatch.setattr(requests, "post", lambda *a, **k: replies.pop(0))
    endpoint = completions.Endpoint(base_url="http://m", api_key="k", model_name="m")
    monkeypatch.setattr(enrichment, "resolve_main_endpoint", lambda: endpoint)
    monkeypatch.setattr(completions, "build_request", lambda *a, **k: ("http://m", {}, {}))
    monkeypatch.setattr(completions, "parse_response", lambda *a: completions.Completion(text="甲,乙", usage={}))
    assert enrichment.extract_keywords_llm("正文", 2) == ["甲", "乙"]
