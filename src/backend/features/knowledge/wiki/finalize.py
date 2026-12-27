"""Finalize：一批摄入结束后的收尾。"""

from __future__ import annotations

import logging
from typing import Dict, List, Set

from features.knowledge.constants import INDEX_SLUG, WIKI_KNOWLEDGE_PAGE_TYPES, WIKI_PAGE_TYPE_INDEX, WIKI_PAGE_TYPE_LABELS, WIKI_PAGE_TYPE_SUMMARY
from features.knowledge.wiki.config import WikiConfig
from features.knowledge.wiki.llm import LLMBudget, WikiLLMError, call_llm
from features.knowledge.wiki.prompts import INDEX_INTRO_PROMPT, append_business_instructions
from features.knowledge.wiki.slug import extract_link_slugs, strip_links_except
from features.knowledge.wiki.store import all_pages, get_page, page_headers, prune_empty_folders, upsert_page
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

# 索引页每个分组最多列多少条，避免上万页的库把索引页撑爆
_MAX_INDEX_ITEMS_PER_GROUP = 200
# 生成导语时参考多少篇文档摘要
_MAX_INTRO_SUMMARIES = 30
# 导语生成失败时的中性兜底，别让收尾因为一次模型抽风就停下
_DEFAULT_INTRO = "# 知识库索引\n\n本页汇总了知识库中已生成的全部条目。"

def finalize_kb_wiki(db: Session, kb_id: str, *, config: WikiConfig, budget: LLMBudget) -> Dict[str, int]:
    """跑完整的收尾流程，返回各步骤的处理计数。"""
    # 导语要等模型：在改动任何页面之前先生成，等待期间不开着事务
    intro = _existing_intro(db, kb_id) or _generate_intro(db, kb_id, config=config, budget=budget)
    pages = [p for p in all_pages(db, kb_id) if p.page_type != WIKI_PAGE_TYPE_INDEX]
    live_slugs: Set[str] = {p.slug for p in pages}
    dead_links_removed = _strip_dead_links(pages, live_slugs)
    _rebuild_backlinks(pages)
    _rebuild_index_page(db, kb_id, pages, intro)
    pruned = prune_empty_folders(db, kb_id)
    db.flush()
    stats = {"pages": len(pages), "dead_links_removed": dead_links_removed, "folders_pruned": pruned}
    logger.info("Wiki 收尾完成 kb=%s: %s", kb_id, stats)
    return stats

def _strip_dead_links(pages: List, live_slugs: Set[str]) -> int:
    removed = 0
    for page in pages:
        current = extract_link_slugs(page.content or "")
        dead = [slug for slug in current if slug not in live_slugs or slug == page.slug]
        if not dead:
            # 即便正文没问题，out_links 也可能因为此前页面被删而过期
            page.out_links = [s for s in (page.out_links or []) if s in live_slugs and s != page.slug]
            continue
        page.content = strip_links_except(page.content or "", live_slugs, self_slug=page.slug)
        page.out_links = extract_link_slugs(page.content)
        removed += len(dead)
    return removed

def _rebuild_backlinks(pages: List) -> None:
    backlinks: Dict[str, List[str]] = {page.slug: [] for page in pages}
    for page in pages:
        for target in page.out_links or []:
            if target in backlinks and page.slug not in backlinks[target]:
                backlinks[target].append(page.slug)
    for page in pages:
        page.in_links = backlinks.get(page.slug, [])

def _existing_intro(db: Session, kb_id: str) -> str:
    existing = get_page(db, kb_id, INDEX_SLUG)
    return ((existing.page_metadata or {}).get("intro") or "") if existing else ""

def _rebuild_index_page(db: Session, kb_id: str, pages: List, intro: str) -> None:
    groups = _group_pages(pages)
    body_parts = [intro.strip()] if intro else []
    for page_type, items in groups:
        label = WIKI_PAGE_TYPE_LABELS.get(page_type, page_type)
        body_parts.append(f"\n## {label}（{len(items)}）\n")
        for item in items[:_MAX_INDEX_ITEMS_PER_GROUP]:
            summary = (item.summary or "").strip()
            line = f"- [[{item.slug}|{item.title}]]"
            if summary:
                line += f" — {summary}"
            body_parts.append(line)
        if len(items) > _MAX_INDEX_ITEMS_PER_GROUP:
            body_parts.append(f"- …… 另有 {len(items) - _MAX_INDEX_ITEMS_PER_GROUP} 条")
    content = "\n".join(body_parts).strip()
    page = upsert_page(
        db,
        kb_id,
        slug=INDEX_SLUG,
        title="知识库索引",
        page_type=WIKI_PAGE_TYPE_INDEX,
        content=content,
        summary=f"全库共 {len(pages)} 个条目的总索引。",
        out_links=[p.slug for p in pages][: _MAX_INDEX_ITEMS_PER_GROUP * 3],
        category_path=[],
    )
    metadata = dict(page.page_metadata or {})
    metadata["intro"] = intro or ""
    page.page_metadata = metadata

def _group_pages(pages: List) -> List:
    grouped: List = []
    for page_type in (*WIKI_KNOWLEDGE_PAGE_TYPES, WIKI_PAGE_TYPE_SUMMARY):
        items = sorted((p for p in pages if p.page_type == page_type), key=lambda p: (p.title or p.slug))
        if items:
            grouped.append((page_type, items))
    return grouped

def _generate_intro(db: Session, kb_id: str, *, config: WikiConfig, budget: LLMBudget) -> str:
    summaries = [
        f"- {p.title}：{p.summary}"
        for p in page_headers(db, kb_id, page_types=(WIKI_PAGE_TYPE_SUMMARY,))
        if (p.summary or "").strip()
    ][:_MAX_INTRO_SUMMARIES]
    db.commit()
    if not summaries:
        return _DEFAULT_INTRO
    prompt = INDEX_INTRO_PROMPT.format(document_summaries="\n".join(summaries), language=config.language)
    prompt = append_business_instructions(prompt, config.content_instructions, "content")
    try:
        raw = call_llm(system=None, user=prompt, budget=budget, temperature=0.3, max_tokens=800, purpose="索引导语",)
    except WikiLLMError as exc:
        logger.warning("Wiki 索引导语生成失败，使用兜底文案: %s", exc)
        return _DEFAULT_INTRO
    return (raw or "").strip() or _DEFAULT_INTRO
