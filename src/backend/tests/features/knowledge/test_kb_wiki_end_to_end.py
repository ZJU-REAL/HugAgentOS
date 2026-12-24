"""Wiki 管线端到端：喂真文档、桩掉模型、检查落库结果与读取面。"""

from __future__ import annotations

import json
import threading
import time

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.db.engine import Base
from core.db.models import UserShadow
from core.infra.time import utc_now
from features.knowledge.constants import INDEX_SLUG
from features.knowledge.models import KBChunk, KBDocument, KBSpace, KBWikiPage
from features.knowledge.wiki import jobs as job_queue
from features.knowledge.wiki import local_graph, local_provider, pipeline
from features.knowledge.wiki.config import WikiConfig
from features.knowledge.wiki.finalize import finalize_kb_wiki
from features.knowledge.wiki.llm import LLMBudget, parse_json_object

KB_ID = "kb_wikitest"
USER_ID = "u_wikitest"
DOC_ID = "doc_alpha"

_DEFAULT_RESPONSES = {
    "候选抽取": lambda: json.dumps(
        {
            "entities": [
                {
                    "name": "示例科技", "slug": "entity/acme", "aliases": ["示例科技有限公司"],
                    "description": "一家做企业级检索产品的公司。", "details": "成立于 2020 年。",
                }
            ],
            "concepts": [
                {
                    "name": "检索增强生成", "slug": "concept/rag", "aliases": ["RAG"],
                    "description": "先检索再生成的技术路线。", "details": "召回文档后交给大模型。",
                }
            ],
        }
    ),
    "引文标注": lambda: json.dumps({"citations": {"entity/acme": ["c001", "c003"], "concept/rag": ["c002"]}, "new_slugs": []}),
    "去重判定": lambda: json.dumps({"merges": {}}),
    "目录规划": lambda: json.dumps(
        {"assignments": [{"slug": "entity/acme", "path": ["组织"]}, {"slug": "concept/rag", "path": ["技术", "检索"]}]}
    ),
    "写页": lambda: "SUMMARY: 该条目的一句话摘要。\n# 条目\n\n正文内容，提到 检索增强生成。",
    "文档摘要": lambda: "SUMMARY: 这篇文档讲示例科技。\n# 示例科技年度报告\n\n概要正文。",
    "索引导语": lambda: "# 测试知识库\n\n本库覆盖企业与检索技术。",
}


@pytest.fixture
def wiki_db(tmp_path):
    """独立的 sqlite 库；local_provider 走自己的 SessionLocal，必须一并指向它。"""
    engine = create_engine(f"sqlite:///{tmp_path}/wiki.db")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    session.add_all(
        [
            UserShadow(user_id=USER_ID, username="wiki-tester"),
            KBSpace(
                kb_id=KB_ID, user_id=USER_ID, name="测试知识库", visibility="private",
                extra_data={"index_modes": ["rag", "wiki"]},
            ),
            KBDocument(
                document_id=DOC_ID, kb_id=KB_ID, title="示例科技年度报告", filename="report.md",
                size_bytes=100, mime_type="text/markdown", storage_key="k", indexing_status="completed",
            ),
            *(
                KBChunk(chunk_id=f"chunk-{index}", kb_id=KB_ID, document_id=DOC_ID, chunk_index=index, content=text)
                for index, text in enumerate(
                    [
                        "示例科技有限公司成立于 2020 年，主营企业级检索产品。",
                        "检索增强生成（RAG）先召回文档再交给大模型生成答案。",
                        "示例科技在 2024 年发布了基于 RAG 的问答平台。",
                    ]
                )
            ),
        ]
    )
    session.commit()
    yield session, Session
    session.close()








@pytest.fixture
def stub_llm(monkeypatch):
    """按提示词特征分派桩响应；返回每个阶段收到的完整提示词。"""
    prompts: dict[str, str] = {}

    def _call(*, system, user, budget=None, purpose="wiki", **kwargs):
        prompts[purpose] = f"{system or ''}\n{user}"
        if budget is not None:
            budget.check()
            budget.record(len(user), 100)
        handler = _DEFAULT_RESPONSES.get(purpose)
        return handler() if handler else "{}"

    for mod in ("extract", "cite", "dedup", "taxonomy"):
        monkeypatch.setattr(
            f"features.knowledge.wiki.{mod}.call_llm_json", lambda **kw: parse_json_object(_call(**kw))
        )
    for mod in ("reduce", "finalize"):
        monkeypatch.setattr(f"features.knowledge.wiki.{mod}.call_llm", _call)
    return prompts


def _point_session_local(monkeypatch, Session):
    monkeypatch.setattr("features.knowledge.wiki.local_provider.SessionLocal", Session)
    monkeypatch.setattr("features.knowledge.wiki.local_graph.SessionLocal", Session)


def run_test_ingest(
    session,
    *,
    config: WikiConfig | None = None,
    max_calls: int = 100,
    finalize: bool = False,
    monkeypatch=None,
    Session=None,
):
    result = pipeline.run_ingest(
        session,
        KB_ID,
        [DOC_ID],
        config=config or WikiConfig(map_parallel=1, reduce_parallel=1),
        budget=LLMBudget(max_calls=max_calls),
    )
    stats = None
    if finalize:
        stats = finalize_kb_wiki(session, KB_ID, config=WikiConfig(), budget=LLMBudget(max_calls=10))
    session.commit()
    if monkeypatch is not None and Session is not None:
        _point_session_local(monkeypatch, Session)
    return result, stats


def test_ingest_creates_linked_pages_with_lineage(wiki_db, stub_llm):
    session, _ = wiki_db
    result, _ = run_test_ingest(session, config=WikiConfig(map_parallel=1, reduce_parallel=1, citation_chunk_batch=8))
    assert (result.documents, result.pages_written, result.summaries_written) == (1, 2, 1)

    pages = {p.slug: p for p in session.query(KBWikiPage).all()}
    assert set(pages) == {"entity/acme", "concept/rag", f"summary/{DOC_ID}"}

    acme = pages["entity/acme"]
    # 血缘：引文标注给的短 ID 必须被映射回真实 chunk_id
    assert acme.chunk_refs == ["chunk-0", "chunk-2"] and acme.source_refs == [DOC_ID]
    assert acme.title == "示例科技" and "示例科技有限公司" in (acme.aliases or [])
    # 目录规划落成真实目录
    assert acme.category_path == ["组织"] and acme.wiki_path == "组织" and acme.folder_id
    # 写页阶段漏链时，自动织链要把正文里的条目名补成 Wiki 链接
    assert "[[concept/rag|检索增强生成]]" in acme.content and "concept/rag" in acme.out_links

    rag = pages["concept/rag"]
    assert rag.chunk_refs == ["chunk-1"] and rag.category_path == ["技术", "检索"]




def test_finalize_builds_index_and_backlinks(wiki_db, stub_llm):
    session, _ = wiki_db
    _, stats = run_test_ingest(session, finalize=True)
    assert stats["pages"] == 3
    index = session.query(KBWikiPage).filter_by(slug=INDEX_SLUG).one()
    assert "实体" in index.content and "概念" in index.content
    # 反向链接由全库 out_links 反推，而不是增量维护
    rag = session.query(KBWikiPage).filter_by(slug="concept/rag").one()
    assert "entity/acme" in (rag.in_links or [])


def test_finalize_strips_dead_links(wiki_db, stub_llm):
    """指向已不存在页面的链接必须降级成纯文本，否则 Wiki 里会积累死链。"""
    session, _ = wiki_db
    run_test_ingest(session)
    acme = session.query(KBWikiPage).filter_by(slug="entity/acme").one()
    acme.content = acme.content + "\n参见 [[entity/ghost|幽灵页]]。"
    acme.out_links = [*(acme.out_links or []), "entity/ghost"]
    session.commit()

    stats = finalize_kb_wiki(session, KB_ID, config=WikiConfig(), budget=LLMBudget(max_calls=10))
    session.commit()
    assert stats["dead_links_removed"] >= 1
    refreshed = session.query(KBWikiPage).filter_by(slug="entity/acme").one()
    assert "[[entity/ghost" not in refreshed.content and "幽灵页" in refreshed.content
    assert "entity/ghost" not in (refreshed.out_links or [])


def test_retract_removes_document_lineage(wiki_db, stub_llm):
    """文档删除后，只由它供源的页面要归档，悬空的分块引用要摘掉。"""
    session, _ = wiki_db
    run_test_ingest(session)
    session.query(KBChunk).filter_by(document_id=DOC_ID).delete()
    session.commit()
    stats = pipeline.run_retract(session, KB_ID, [DOC_ID])
    assert stats["archived"] == 3, "三个页面都只有这一个来源，应全部归档"
    assert session.query(KBWikiPage).filter(KBWikiPage.deleted_at.is_(None)).all() == []


def test_read_surface_matches_expected_shape(wiki_db, stub_llm, monkeypatch):
    """读取面的字段是路由、MCP 工具与前端组件的共同契约，形状不能漂。"""
    session, Session = wiki_db
    run_test_ingest(session, finalize=True, monkeypatch=monkeypatch, Session=Session)
    stats = local_provider.wiki_stats(KB_ID)
    assert stats["total_pages"] == 4 and stats["pages_by_type"]["entity"] == 1

    page = local_provider.wiki_read_page(KB_ID, "entity/acme")
    for key in (
        "slug", "title", "page_type", "type_label", "summary", "aliases", "category_path",
        "wiki_path", "out_links", "in_links", "source_refs", "chunk_refs", "content", "related_pages",
    ):
        assert key in page, f"读取面缺少字段 {key}"
    assert page["type_label"] == "实体"
    # 相关页要带上可读标题，否则模型和用户看到的都是一串拼音
    assert page["related_pages"][0]["title"] == "检索增强生成"




def test_source_chunks_fall_back_when_refs_are_stale(wiki_db, stub_llm, monkeypatch):
    """页面被改写或文档重新索引后 chunk_refs 会对不上，此时退回该文档前几块。"""
    session, Session = wiki_db
    run_test_ingest(session, monkeypatch=monkeypatch, Session=Session)
    session.query(KBWikiPage).filter_by(slug="entity/acme").one().chunk_refs = ["chunk-does-not-exist"]
    session.commit()
    result = local_provider.wiki_source_chunks(KB_ID, "entity/acme", max_chunks=2)
    assert len(result["chunks"]) == 2, "对不上时不该空手而归"


def test_search_ranks_title_hits_above_body(wiki_db, stub_llm, monkeypatch):
    session, Session = wiki_db
    run_test_ingest(session, monkeypatch=monkeypatch, Session=Session)
    result = local_provider.wiki_search(KB_ID, "检索增强生成", limit=5)
    assert result["pages"] and result["pages"][0]["slug"] == "concept/rag"






def test_folders_report_recursive_page_counts(wiki_db, stub_llm, monkeypatch):
    session, Session = wiki_db
    run_test_ingest(session, monkeypatch=monkeypatch, Session=Session)
    by_name = {f["name"]: f for f in local_provider.wiki_folders(KB_ID)["folders"]}
    assert {"组织", "技术"} <= set(by_name)
    # 「技术」下的页面挂在子目录「检索」里，递归计数必须能看到它
    assert by_name["技术"]["page_count"] == 1 and by_name["技术"]["has_children"] is True
    assert by_name["组织"]["has_children"] is False


def test_graph_ego_mode_centres_on_node(wiki_db, stub_llm, monkeypatch):
    session, Session = wiki_db
    run_test_ingest(session, finalize=True, monkeypatch=monkeypatch, Session=Session)
    graph = local_graph.wiki_graph(KB_ID, mode="ego", center="entity/acme", depth=1)
    slugs = {n["slug"] for n in graph["nodes"]}
    assert "entity/acme" in slugs and "concept/rag" in slugs
    assert graph["edges"], "两页之间有链接，应产出边"




def test_ingest_is_idempotent_on_rerun(wiki_db, stub_llm):
    """同一批文档重跑不该产生重复页——slug 复用规则要真的生效。"""
    session, _ = wiki_db
    run_test_ingest(session)
    first = session.query(KBWikiPage).count()
    run_test_ingest(session)
    assert session.query(KBWikiPage).count() == first
    assert session.query(KBWikiPage).filter_by(slug="entity/acme").one().version >= 2


def test_concurrent_stages_never_touch_the_session(wiki_db, stub_llm):
    """并发段绝不能碰 session。"""
    session, _ = wiki_db
    main_thread = threading.get_ident()
    offenders: list[str] = []
    real_query = session.query

    def _tracking_query(*args, **kwargs):
        if threading.get_ident() != main_thread:
            offenders.append(threading.current_thread().name)
        return real_query(*args, **kwargs)

    session.query = _tracking_query  # type: ignore[method-assign]
    try:
        run_test_ingest(session, config=WikiConfig(map_parallel=4, reduce_parallel=4))
    finally:
        session.query = real_query  # type: ignore[method-assign]
    assert offenders == [], f"这些线程在并发段里查了库：{offenders}"


def test_quota_stops_generation_without_failing(wiki_db, stub_llm):
    """超额是设计好的刹车：已生成的部分保留，作业不算失败。"""
    session, _ = wiki_db
    result, _ = run_test_ingest(session, max_calls=1)
    assert result.quota_exceeded is True






def test_custom_instructions_reach_every_stage(wiki_db, stub_llm):
    """用户填的要求必须真的送达每个阶段的模型调用。"""
    session, _ = wiki_db
    run_test_ingest(
        session,
        config=WikiConfig(
            map_parallel=1, reduce_parallel=1,
            extraction_instructions="重点关注补助金额与申报条件",
            content_instructions="每页开头先给一句话结论",
        ),
    )
    for stage in ("候选抽取", "引文标注"):
        assert "重点关注补助金额与申报条件" in stub_llm[stage], f"{stage} 未收到抽取要求"
    for stage in ("写页", "文档摘要"):
        assert "每页开头先给一句话结论" in stub_llm[stage], f"{stage} 未收到撰写要求"
    assert "重点关注补助金额与申报条件" not in stub_llm["写页"]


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








def test_jobs_are_serial_per_knowledge_base_but_not_across_them(wiki_db):
    """同一个库同时只允许一批在跑，但一个大库不能把其他库堵死，合批也不能跨库。"""
    session, _ = wiki_db
    session.add(KBSpace(kb_id="kb_other", user_id=USER_ID, name="别的库", visibility="private"))
    session.commit()
    for kb_id, doc in ((KB_ID, "doc-a"), (KB_ID, "doc-b"), ("kb_other", "theirs")):
        job_queue.enqueue_ingest(session, kb_id, [doc])
    assert job_queue.claim_next_job(session, "worker-1").kb_id == KB_ID
    assert job_queue.claim_next_job(session, "worker-2").kb_id == "kb_other"
    assert job_queue.claim_next_job(session, "worker-3") is None
    siblings = job_queue.claim_sibling_ingest_jobs(session, "worker-1", KB_ID, limit=10)
    assert [s.payload["document_ids"] for s in siblings] == [["doc-b"]]


def test_a_dead_workers_knowledge_base_is_taken_over(wiki_db):
    """持有者死了（心跳停摆）之后这个库必须能被接管，不能因为互斥而永远卡住。"""
    session, _ = wiki_db
    job_queue.enqueue_ingest(session, KB_ID, ["doc-a"])
    claimed = job_queue.claim_next_job(session, "worker-1")
    assert claimed is not None
    claimed.heartbeat_at = utc_now() - job_queue.STALE_AFTER * 2
    session.commit()
    retaken = job_queue.claim_next_job(session, "worker-2")
    assert retaken is not None and retaken.job_id == claimed.job_id


def test_one_long_document_uses_the_whole_map_budget(wiki_db, stub_llm, monkeypatch):
    """引文标注按批并发，但在途调用不超过 map_parallel，结果与逐批执行一致。"""
    from features.knowledge.wiki import cite

    session, _ = wiki_db
    lock, live, peak = threading.Lock(), [0], [0]
    answer = cite.call_llm_json

    def tracked(**kwargs):
        with lock:
            live[0] += 1
            peak[0] = max(peak[0], live[0])
        time.sleep(0.03)
        with lock:
            live[0] -= 1
        return answer(**kwargs)

    def lineage():
        return {slug: list(page.chunk_refs or []) for slug, page in get_pages_by_slug(session).items()}

    def ingest(parallel):
        run_test_ingest(session, config=WikiConfig(map_parallel=parallel, reduce_parallel=1, citation_chunk_batch=1))
        return lineage()

    monkeypatch.setattr(cite, "call_llm_json", tracked)
    serial = ingest(1)
    assert peak[0] == 1
    assert ingest(2) == serial
    assert peak[0] == 2


def get_pages_by_slug(session):
    from features.knowledge.wiki.store import all_pages

    return {page.slug: page for page in all_pages(session, KB_ID)}
