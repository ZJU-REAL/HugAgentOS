from core.infra.time import utc_now as _now
from features.knowledge.wiki import jobs as job_queue
from features.knowledge.wiki.jobs import STALE_AFTER
from tests.features.knowledge.kb_wiki_end_to_end_support import (
    KBSpace,
    KB_ID,
    USER_ID,
    WikiConfig,
    json,
    patch_wiki_llm,
    run_test_ingest,
    wiki_db,  # noqa: F401 (fixture)
)


def _add_other_kb(session):
    session.add(
        KBSpace(kb_id="kb_other", user_id=USER_ID, name="别的库", visibility="private", extra_data={"index_modes": ["wiki"]})
    )
    session.commit()


def test_custom_instructions_reach_every_stage(wiki_db, monkeypatch):
    """用户填的要求必须真的送达每个阶段的模型调用。"""
    session, _ = wiki_db
    seen: dict[str, str] = {}
    replies = {
        "候选抽取": json.dumps({"entities": [{"name": "示例科技", "slug": "entity/acme", "aliases": [], "description": "d", "details": "x"}], "concepts": []}),
        "引文标注": json.dumps({"citations": {"entity/acme": ["c001"]}, "new_slugs": []}),
        "去重判定": json.dumps({"merges": {}}),
        "目录规划": json.dumps({"assignments": []}),
        "写页": "SUMMARY: 摘要\n# 标题\n正文",
        "文档摘要": "SUMMARY: 摘要\n# 标题\n正文",
    }

    def _capture(*, system, user, budget=None, purpose="wiki", **kwargs):
        seen[purpose] = f"{system or ''}\n{user}"
        if budget is not None:
            budget.record(len(user), 10)
        return replies.get(purpose, "{}")

    patch_wiki_llm(monkeypatch, _capture, include_finalize=False)
    run_test_ingest(
        session,
        config=WikiConfig(
            map_parallel=1, reduce_parallel=1,
            extraction_instructions="重点关注补助金额与申报条件",
            content_instructions="每页开头先给一句话结论",
        ),
    )
    for stage in ("候选抽取", "引文标注"):
        assert "重点关注补助金额与申报条件" in seen[stage], f"{stage} 未收到抽取要求"
        assert "<extraction_business_instructions>" in seen[stage]
    for stage in ("写页", "文档摘要"):
        assert "每页开头先给一句话结论" in seen[stage], f"{stage} 未收到撰写要求"
        assert "<content_business_instructions>" in seen[stage]
    assert "重点关注补助金额与申报条件" not in seen["写页"]


def test_worker_batches_sibling_ingest_jobs(wiki_db):
    """同库的多个待跑摄入作业要被合并成一批。"""
    session, _ = wiki_db
    first = job_queue.enqueue_ingest(session, KB_ID, ["doc-a"])
    job_queue.enqueue_ingest(session, KB_ID, ["doc-b"])
    job_queue.enqueue_ingest(session, KB_ID, ["doc-c"])
    claimed = job_queue.claim_next_job(session, "worker-1")
    assert claimed is not None and claimed.job_id == first.job_id
    siblings = job_queue.claim_sibling_ingest_jobs(session, "worker-1", KB_ID, limit=4)
    assert [s.payload["document_ids"] for s in siblings] == [["doc-b"], ["doc-c"]]
    job_queue.finish_jobs(session, [claimed.job_id, *(s.job_id for s in siblings)])
    assert job_queue.kb_job_summary(session, KB_ID)["generating"] is False


def test_batching_never_crosses_knowledge_bases(wiki_db):
    """跨库合批会让一个大库把其他库饿死。"""
    session, _ = wiki_db
    _add_other_kb(session)
    job_queue.enqueue_ingest(session, KB_ID, ["mine"])
    job_queue.enqueue_ingest(session, "kb_other", ["theirs"])
    siblings = job_queue.claim_sibling_ingest_jobs(session, "worker-1", KB_ID, limit=10)
    assert all(s.kb_id == KB_ID for s in siblings)


def test_one_knowledge_base_runs_one_batch_at_a_time(wiki_db):
    """同一个库同时只允许一批在跑。"""
    session, _ = wiki_db
    job_queue.enqueue_ingest(session, KB_ID, ["doc-a"])
    job_queue.enqueue_ingest(session, KB_ID, ["doc-b"])
    assert job_queue.claim_next_job(session, "worker-1") is not None
    assert job_queue.claim_next_job(session, "worker-2") is None


def test_a_busy_knowledge_base_does_not_block_other_ones(wiki_db):
    """同库串行不能退化成全局串行，否则一个大库会把其他库全堵死。"""
    session, _ = wiki_db
    _add_other_kb(session)
    job_queue.enqueue_ingest(session, KB_ID, ["mine"])
    job_queue.enqueue_ingest(session, "kb_other", ["theirs"])
    first = job_queue.claim_next_job(session, "worker-1")
    second = job_queue.claim_next_job(session, "worker-2")
    assert first is not None and second is not None
    assert {first.kb_id, second.kb_id} == {KB_ID, "kb_other"}


def test_a_dead_workers_knowledge_base_is_taken_over(wiki_db):
    """持有者死了（心跳停摆）之后这个库必须能被接管，不能因为互斥而永远卡住。"""
    session, _ = wiki_db
    job_queue.enqueue_ingest(session, KB_ID, ["doc-a"])
    claimed = job_queue.claim_next_job(session, "worker-1")
    assert claimed is not None
    claimed.heartbeat_at = _now() - STALE_AFTER * 2
    session.commit()
    retaken = job_queue.claim_next_job(session, "worker-2")
    assert retaken is not None and retaken.job_id == claimed.job_id
