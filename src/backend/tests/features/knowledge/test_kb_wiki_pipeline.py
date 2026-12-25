"""自建知识库 Wiki 生成管线里「错了很难被发现」的规则。"""

from __future__ import annotations

import pytest

from features.knowledge.wiki import linkify, llm, slug as slug_mod
from features.knowledge.wiki.cite import apply_citations, split_into_batches
from features.knowledge.wiki.config import MAX_CUSTOM_INSTRUCTIONS_LENGTH, WikiConfig, normalize_index_modes
from features.knowledge.wiki.dedup import apply_merges, select_candidates
from features.knowledge.wiki.extract import CandidateItem, parse_candidates
from features.knowledge.wiki.prompts import append_business_instructions
from features.knowledge.wiki.store import clean_category_path


class _Chunk:
    def __init__(self, chunk_id: str, content: str) -> None:
        self.chunk_id = chunk_id
        self.content = content


class _Page:
    def __init__(self, slug: str, title: str, page_type: str, aliases=None, summary="") -> None:
        self.slug = slug
        self.title = title
        self.page_type = page_type
        self.aliases = aliases or []
        self.summary = summary


def test_index_modes_default_to_rag_for_legacy_spaces():
    """历史知识库的 metadata 里没有这个键，读出来必须是仅 RAG——
    它们确实已经建好了向量索引，误判成"什么都没建"会让检索整个失效。"""
    for raw in (None, [], ["nonsense"]):
        assert normalize_index_modes(raw) == ["rag"]




@pytest.mark.parametrize("raw,expected", [
    ("acme-corp", "entity/acme-corp"),  # 缺类型前缀时补默认类型
    ("entity/Acme Corp", "entity/acme-corp"),
    ("entity／acme／corp", "entity/acme-corp"),  # 全角斜杠与多余层级
    # 摘要页的名字段是文档 ID，被 slugify 改写就再也对不回文档了
    ("summary/doc_A1b2C3d4", "summary/doc_A1b2C3d4"),
])
def test_normalize_slug(raw, expected):
    assert slug_mod.normalize_slug(raw, default_type="entity") == expected


def test_slug_handles_round_trip():
    """高熵 slug 换成短句柄给模型，输出后必须能原样还原。"""
    handles = slug_mod.SlugHandles(["summary/doc_deadbeef", "entity/acme"])
    handle = handles.handle_for("summary/doc_deadbeef")
    assert handle == "ref-1"

    restored = handles.restore(f"参见 [[{handle}|某文档]] 与 [[ref-2|Acme]]。")
    assert "[[summary/doc_deadbeef|某文档]]" in restored
    assert "[[entity/acme|Acme]]" in restored


def test_strip_links_except_removes_invented_and_self_links():
    content = "见 [[entity/real|真页]]、[[entity/fake|臆造]] 和 [[entity/self|本页]]。"
    cleaned = slug_mod.strip_links_except(
        content, ["entity/real", "entity/self"], self_slug="entity/self"
    )
    assert "[[entity/real|真页]]" in cleaned
    assert "[[entity/fake" not in cleaned and "臆造" in cleaned
    assert "[[entity/self" not in cleaned and "本页" in cleaned


def test_linkify_never_touches_fenced_code():
    """代码块排在正文之前：每个目标只链第一处，只有真正跳过围栏才会链到后面那处散文。"""
    content = "```python\n# 示例科技 的配置\nx = 1\n```\n\n正文提到示例科技。\n"
    result = linkify.linkify_content(content, {"entity/acme": ["示例科技"]})

    code_block, _, prose = result.partition("```\n")
    assert "[[entity/acme" not in code_block, "代码块内的同名文本不得被改写"
    assert "# 示例科技 的配置" in code_block
    assert "[[entity/acme|示例科技]]" in prose, "跳过围栏后应链到正文那处"






@pytest.mark.parametrize("content,targets,expected", [
    ("配置项 `示例科技` 与已有链接 [示例科技](http://x) 以及 [[entity/acme|示例科技]]。",
     {"entity/acme": ["示例科技"]},
     "配置项 `示例科技` 与已有链接 [示例科技](http://x) 以及 [[entity/acme|示例科技]]。"),
    # 标题被改写会让目录锚点漂移；每个目标只链第一处
    ("## 示例科技 概览\n\n示例科技 很有名。示例科技 又出现了。", {"entity/acme": ["示例科技"]},
     "## 示例科技 概览\n\n[[entity/acme|示例科技]] 很有名。示例科技 又出现了。"),
    # 短名先匹配会把长名切碎
    ("示例科技有限公司 是承建方。", {"entity/full": ["示例科技有限公司"], "entity/short": ["示例科技"]},
     "[[entity/full|示例科技有限公司]] 是承建方。"),
    ("RAGTIME 不是 RAG 。", {"concept/rag": ["RAG"]}, "RAGTIME 不是 [[concept/rag|RAG]] 。"),
])
def test_linkify_only_rewrites_safe_places(content, targets, expected):
    assert linkify.linkify_content(content, targets) == expected










def test_batch_short_ids_are_globally_continuous():
    """短 ID 每批重置的话，多批结果合并回来就会撞号、把引文挂到错误的分块上。"""
    chunks = [_Chunk(f"real-{i}", f"内容{i}") for i in range(5)]
    batches = split_into_batches(chunks, 2)
    ids = [short for batch in batches for short, _ in batch]
    assert ids == ["c001", "c002", "c003", "c004", "c005"]






def test_apply_citations_drops_unsupported_items():
    """一条引文都拿不到的候选是模型的过度联想——留着只会产出没有出处的空壳页。"""
    items = [
        CandidateItem(slug="entity/a", name="甲", page_type="entity"),
        CandidateItem(slug="entity/b", name="乙", page_type="entity"),
    ]
    kept = apply_citations(items, {"entity/a": ["c1", "c2"]}, max_chunks=10)
    assert [i.slug for i in kept] == ["entity/a"]
    assert kept[0].chunk_ids == ["c1", "c2"]




def test_parse_candidates_splits_entities_and_concepts():
    parsed = parse_candidates(
        {
            "entities": [
                {"name": "示例科技", "slug": "entity/acme", "aliases": ["Acme", "示例科技"]}
            ],
            "concepts": [{"name": "检索增强生成", "slug": "concept/rag", "aliases": ["RAG"]}],
        }
    )
    by_slug = {item.slug: item for item in parsed}
    assert by_slug["entity/acme"].page_type == "entity"
    assert by_slug["concept/rag"].page_type == "concept"
    # 与本名重复的别名要剔掉，否则织链时会自己链自己
    assert by_slug["entity/acme"].aliases == ["Acme"]
    assert parse_candidates({"entities": [{"name": ""}, {"slug": "entity/x"}, "垃圾"]}) == []






def test_select_candidates_never_crosses_page_type():
    """实体与概念永远不合并：同名的公司和以它命名的方法论是两件事。"""
    item = CandidateItem(slug="entity/rag", name="RAG", page_type="entity")
    pages = [_Page("concept/rag", "RAG", "concept")]
    assert select_candidates(item, pages) == []
    same = _Page("entity/other", "RAG", "entity")
    assert select_candidates(item, [*pages, same]) == [(same, 1.0)]


def test_apply_merges_folds_aliases_and_citations():
    """合并的意义在于两边证据汇总到一页；只改 slug 不搬证据等于丢数据。"""
    target = CandidateItem(
        slug="entity/acme", name="示例科技", page_type="entity", chunk_ids=["c1"]
    )
    source = CandidateItem(
        slug="entity/acme-corp",
        name="示例科技有限公司",
        page_type="entity",
        chunk_ids=["c2"],
    )
    merged = apply_merges([target, source], {"entity/acme-corp": "entity/acme"})

    assert [i.slug for i in merged] == ["entity/acme"]
    assert merged[0].chunk_ids == ["c1", "c2"]
    assert "示例科技有限公司" in merged[0].aliases




def test_clean_category_path_drops_type_labels_and_caps_depth():
    """把「实体」当目录名是模型的常见错误——那是类型不是分类。"""
    assert clean_category_path(["组织／下属单位", "组织"]) == ["组织", "下属单位"]
    assert clean_category_path(["实体", "组织", "地方机构", "第四级"]) == [
        "组织",
        "地方机构",
        "第四级",
    ]




@pytest.mark.parametrize("raw,expected", [
    ('```json\n{"merges": {"a": "b"}}\n```', {"merges": {"a": "b"}}),
    # 字符串里的字面换行：提示词禁止过，但仍是最常见的解析失败原因
    ('{"details": "第一行\n第二行"}', {"details": "第一行\n第二行"}),
    ('好的，结果如下：\n{"citations": {"entity/a": ["c1"]}}\n希望有帮助。', {"citations": {"entity/a": ["c1"]}}),
    # 解析不出要返回 None 让调用方降级，而不是抛异常连累整批作业
    ("完全不是 JSON", None),
    ("", None),
])
def test_parse_json_object(raw, expected):
    assert llm.parse_json_object(raw) == expected






def test_business_instructions_are_appended_last_and_tagged():
    """自定义内容必须排在系统规则之后、装在自己的标签里，并声明冲突时以系统规则为准。"""
    result = append_business_instructions("系统规则正文", "多关注申报条件", "extraction")

    assert result.startswith("系统规则正文")
    assert "<extraction_business_instructions>" in result
    assert "多关注申报条件" in result
    assert "以系统规则为准" in result
    assert append_business_instructions("系统规则", "   \n ", "content") == "系统规则"






def test_wiki_config_clamps_out_of_range_values():
    """并发直接决定打给模型网关的压力，业务说明过长会挤占证据的上下文预算。"""
    config = WikiConfig.from_metadata(
        {
            "wiki_config": {
                "map_parallel": 9999,
                "citation_chunk_batch": 0,
                "granularity": "weird",
                "extraction_instructions": "很长" * 5000,
                "content_instructions": "  两端留白应被去掉  ",
            }
        }
    )
    assert len(config.extraction_instructions) == MAX_CUSTOM_INSTRUCTIONS_LENGTH
    assert config.content_instructions == "两端留白应被去掉"
    assert (config.map_parallel, config.citation_chunk_batch) == (16, 1)
    assert config.granularity == "standard"


