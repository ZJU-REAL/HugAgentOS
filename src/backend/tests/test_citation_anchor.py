"""统一证据锚点：发号连续、四层提取降级、回注、跳过与错误放行、跨轮续号。"""

import json

import pytest
from core.agent.citations.allocator import (
    CITATION_ALLOCATOR,
    AnchorAllocator,
    anchor_start_for_chat,
    attach_allocator,
    collect_citation_dicts,
    resolve_allocator,
)
from core.agent.citations.anchor import annotate_tool_result


@pytest.fixture(autouse=True)
def _clear_allocator_ctx():
    token = CITATION_ALLOCATOR.set(None)
    yield
    CITATION_ALLOCATOR.reset(token)


def _annotate(tool, payload, start=1):
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    return text, *annotate_tool_result(tool, "call-1", text, AnchorAllocator(start))


@pytest.mark.parametrize(
    "tool, payload, path, title, snippet",
    [
        # 配置映射（L2）
        (
            "internet_search",
            {"result": {"results": [{"title": "报告A", "url": "https://a.com", "content": "内容A"}]}},
            ("result", "results"),
            "报告A",
            "内容A",
        ),
        (
            "retrieve_dataset_content",
            {"items": [{"文件名称": "政策文件", "文件内容": "第一条……", "document_id": "d1"}]},
            ("items",),
            "政策文件",
            "第一条",
        ),
        (
            "search_company",
            {"items": [{"企业名称": "某某科技", "法定代表人": "张三", "企业状态": "存续"}]},
            ("items",),
            "某某科技",
            "张三",
        ),
        # 自声明（L1）
        ("some_new_tool", {"data": 1, "__citations__": [{"title": "来源乙"}]}, ("__citations__",), "来源乙", ""),
        # 启发式（L3）
        ("brand_new_tool", {"ok": True, "items": [{"title": "条目1", "snippet": "s1"}]}, ("items",), "条目1", "s1"),
        ("another_tool", {"total": 2, "hits": [{"name": "甲"}, {"name": "乙"}]}, ("hits",), "甲", ""),
    ],
)
def test_list_results_are_numbered_per_item(tool, payload, path, title, snippet):
    _, new_text, items = _annotate(tool, payload, start=5)
    rows = json.loads(new_text)
    for key in path:
        rows = rows[key]
    assert [c.id for c in items] == [r["cite_id"] for r in rows] == [f"e{5 + i}" for i in range(len(rows))]
    assert [c.item_index for c in items] == list(range(len(rows)))
    assert items[0].title == title and snippet in items[0].snippet


@pytest.mark.parametrize(
    "url, expected",
    [
        ("//example.com/a", "https://example.com/a"),
        ("example.gov.cn/path", "https://example.gov.cn/path"),
        ("javascript:alert(1)", ""),
        ("/relative", ""),
        ("plain", ""),
    ],
)
def test_only_web_addresses_become_citation_links(url, expected):
    _, _, items = _annotate("internet_search", {"result": {"results": [{"title": "A", "url": url}]}})
    assert items[0].url == expected


@pytest.mark.parametrize(
    "tool, payload",
    [
        ("get_chain_information", {"result": "产业链分析：上游原材料、中游制造、下游应用"}),
        ("opaque_tool", {"answer": "42", "unit": "无"}),
    ],
)
def test_opaque_results_get_one_whole_anchor(tool, payload):
    _, new_text, items = _annotate(tool, payload)
    assert [(c.id, c.item_index) for c in items] == [("e1", -1)]
    assert json.loads(new_text)["cite_id"] == "e1"


def test_plain_text_result_footer():
    _, new_text, items = _annotate("web_fetch_like_tool", "纯文本网页内容……")
    assert len(items) == 1 and items[0].snippet.startswith("纯文本")
    assert new_text.endswith("[cite_id: e1]")


@pytest.mark.parametrize(
    "tool, payload",
    [
        ("internet_search", "not-json at all"),
        ("pin_to_workspace", {"ok": True, "pinned": [{"file_id": "abc"}]}),
        ("get_industry_news", {"error": "上游超时", "items": []}),
        ("retrieve_local_kb", {"items": []}),
        ("web_fetch", ""),
    ],
    ids=["unparsable", "skipped_tool", "error", "empty", "garbage"],
)
def test_results_without_evidence_pass_through(tool, payload):
    text, new_text, items = _annotate(tool, payload)
    assert new_text == text and items == []


def test_collect_reads_allocator_registry_from_contextvar():
    assert collect_citation_dicts("call-9") == []
    alloc = AnchorAllocator()
    CITATION_ALLOCATOR.set(alloc)
    _, items = annotate_tool_result("retrieve_local_kb", "call-9", '{"items": [{"title": "文档"}]}', alloc)
    alloc.register("call-9", items)
    assert [(c["id"], c["item_index"]) for c in collect_citation_dicts("call-9")] == [("e1", 0)]
    assert collect_citation_dicts("call-x") == []


def test_anchor_start_reads_only_the_citations_of_recent_rows(monkeypatch):
    """跨轮续号只从库里取 metadata.citations，不搬整行或整份 metadata。"""
    from sqlalchemy import event

    from core.foundation.db.models import ChatMessage, ChatSession
    from tests.db_support import memory_engine, session_factory, share_factory

    assert anchor_start_for_chat(None) == 1
    engine = memory_engine(tables=[ChatSession.__table__, ChatMessage.__table__])
    sessions = session_factory(engine)
    with sessions() as db:
        db.add(ChatSession(chat_id="c", user_id="u"))
        extras = [
            {"citations": [{"id": "e3"}, {"id": "e7"}], "segments": [{"text": "x" * 500}]},
            {"citations": "garbage"},
            {"citations": [{"id": "not-an-anchor"}, "junk", {"id": "e5"}]},
            {},
        ]
        for seq, extra in enumerate(extras, start=1):
            db.add(
                ChatMessage(
                    message_id=f"m{seq}", chat_id="c", chat_seq=seq, role="assistant", content="body", extra_data=extra
                )
            )
        db.commit()
    statements = []
    event.listen(
        engine, "before_cursor_execute", lambda conn, cursor, statement, *a: statements.append(statement)
    )
    share_factory(monkeypatch, sessions)

    assert anchor_start_for_chat("c") == 8
    (scan,) = [s for s in statements if "chat_messages" in s]
    assert "model_steps" not in scan and "content" not in scan


class _FakeAgent:
    """最小 agent 桩：只需要能挂属性。"""


def test_allocator_on_the_agent_is_shared_across_task_contexts():
    """回归：编排层曾只写 ContextVar，而 agent 在另一个 task 执行，中间件另建发号器，引用 id 对不上；
    中间件也曾漏调 register()，SSE citations 为空。同一 run 的编号必须接续。"""
    agent = _FakeAgent()
    alloc = attach_allocator(agent, AnchorAllocator())
    CITATION_ALLOCATOR.set(None)
    for call_id in ("call-1", "call-2"):
        middleware_alloc = resolve_allocator(agent)
        assert middleware_alloc is alloc
        _, items = annotate_tool_result(
            "internet_search", call_id, '{"result": {"results": [{"title": "A"}, {"title": "B"}]}}', middleware_alloc
        )
        middleware_alloc.register(call_id, items)
    assert [c["id"] for c in collect_citation_dicts("call-1", alloc)] == ["e1", "e2"]
    assert [c["id"] for c in collect_citation_dicts("call-2", alloc)] == ["e3", "e4"]
