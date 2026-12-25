"""Pass 1..N：分块引文标注。"""

from __future__ import annotations

import logging
from functools import partial
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from features.knowledge.wiki.config import WikiConfig
from features.knowledge.wiki.extract import CandidateItem, parse_candidates
from features.knowledge.wiki.llm import LLMBudget, call_llm_json
from features.knowledge.wiki.prompts import CHUNK_CITATION_PROMPT, append_business_instructions
from features.knowledge.wiki.slug import normalize_slug

logger = logging.getLogger(__name__)

# 单块进提示词的正文上限：超长块截断，避免一块把整批预算吃光
_MAX_CHUNK_CHARS = 3000
# 候选清单里每条附带的说明长度
_MAX_DESC_CHARS = 120

def _xml_escape(text: str) -> str:
    return str(text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

def split_into_batches(chunks: Sequence[Any], batch_size: int) -> List[List[Tuple[str, Any]]]:
    """把分块切成批，并给每块配一个批内短 ID。"""
    numbered = [(f"c{index:03d}", chunk) for index, chunk in enumerate(chunks, start=1)]
    size = max(1, batch_size)
    return [numbered[start : start + size] for start in range(0, len(numbered), size)]

def render_candidates_xml(candidates: Sequence[CandidateItem]) -> str:
    lines = []
    for item in candidates:
        alias_text = "，".join(item.aliases[:5])
        desc = (item.description or item.details or "")[:_MAX_DESC_CHARS]
        lines.append(
            f'  <candidate slug="{_xml_escape(item.slug)}" name="{_xml_escape(item.name)}">'
            f"{_xml_escape(desc)}"
            + (f"（别名：{_xml_escape(alias_text)}）" if alias_text else "")
            + "</candidate>"
        )
    return "\n".join(lines) if lines else "  （本文档暂无候选条目）"

def render_chunks_xml(batch: Sequence[Tuple[str, Any]]) -> str:
    lines = []
    for short_id, chunk in batch:
        content = str(getattr(chunk, "content", "") or "")[:_MAX_CHUNK_CHARS]
        lines.append(f'  <c id="{short_id}">{_xml_escape(content)}</c>')
    return "\n".join(lines)

def _parse_citations(payload: Optional[Dict[str, Any]]) -> Dict[str, List[str]]:
    raw = (payload or {}).get("citations")
    if not isinstance(raw, dict):
        return {}
    result: Dict[str, List[str]] = {}
    for slug, chunk_ids in raw.items():
        normalized = normalize_slug(slug)
        if not normalized or not isinstance(chunk_ids, list):
            continue
        ids = [str(c).strip() for c in chunk_ids if str(c or "").strip()]
        if ids:
            result.setdefault(normalized, []).extend(ids)
    return result

def _parse_new_slugs(payload: Optional[Dict[str, Any]]) -> Tuple[List[CandidateItem], Dict[str, List[str]]]:
    raw = (payload or {}).get("new_slugs")
    if not isinstance(raw, list):
        return [], {}
    entities = [e for e in raw if isinstance(e, dict) and str(e.get("type") or "") == "entity"]
    concepts = [e for e in raw if isinstance(e, dict) and str(e.get("type") or "") != "entity"]
    items = parse_candidates({"entities": entities, "concepts": concepts})
    citations: Dict[str, List[str]] = {}
    by_name = {str(e.get("slug") or ""): e for e in raw if isinstance(e, dict)}
    for item in items:
        source = by_name.get(item.slug) or {}
        chunk_ids = [str(c).strip() for c in (source.get("source_chunks") or []) if str(c or "").strip()]
        if chunk_ids:
            citations[item.slug] = chunk_ids
    return items, citations

CitationBatch = List[Tuple[str, Any]]

def citation_calls(
    *,
    candidates: Sequence[CandidateItem],
    chunks: Sequence[Any],
    config: WikiConfig,
    budget: LLMBudget,
) -> List[Tuple[CitationBatch, Callable[[], Optional[Dict[str, Any]]]]]:
    """每批分块一次模型调用；各批互不依赖，由调用方决定并发，结果交给 :func:`merge_citations`。"""
    if not candidates or not chunks:
        return []
    candidates_xml = render_candidates_xml(candidates)

    def ask(batch: CitationBatch) -> Optional[Dict[str, Any]]:
        prompt = CHUNK_CITATION_PROMPT.format(
            language=config.language,
            candidate_slugs=candidates_xml,
            chunks_xml=render_chunks_xml(batch),
        )
        prompt = append_business_instructions(prompt, config.extraction_instructions, "extraction")
        return call_llm_json(
            system=None,
            user=prompt,
            budget=budget,
            temperature=0.0,
            max_tokens=4000,
            purpose="引文标注",
        )
    return [(batch, partial(ask, batch)) for batch in split_into_batches(chunks, config.citation_chunk_batch)]

def merge_citations(
    answers: Sequence[Tuple[CitationBatch, Optional[Dict[str, Any]]]],
) -> Tuple[Dict[str, List[str]], List[CandidateItem]]:
    """按批次顺序合并各批回答：条目 → 支撑分块，以及标注时新发现的条目。"""
    merged: Dict[str, List[str]] = {}
    discovered: Dict[str, CandidateItem] = {}
    for batch, payload in answers:
        if payload is None:
            continue
        short_to_real = {short_id: getattr(chunk, "chunk_id", "") for short_id, chunk in batch}
        new_items, new_citations = _parse_new_slugs(payload)
        for item in new_items:
            discovered.setdefault(item.slug, item)
        for slug, short_ids in {**_parse_citations(payload), **new_citations}.items():
            for short_id in short_ids:
                real_id = short_to_real.get(short_id)
                if not real_id:
                    continue  # 模型引了不在本批的 ID，丢弃
                bucket = merged.setdefault(slug, [])
                if real_id not in bucket:
                    bucket.append(real_id)
    logger.info("Wiki 引文标注完成：%d 批，%d 个条目获得引文，新发现 %d 个条目", len(answers), len(merged), len(discovered),)
    return merged, list(discovered.values())

def apply_citations(
    candidates: Sequence[CandidateItem], citations: Dict[str, List[str]], *, max_chunks: int
) -> List[CandidateItem]:
    """把引文结果回填到候选条目上，并丢掉一条引文都没拿到的条目。"""
    kept: List[CandidateItem] = []
    for item in candidates:
        chunk_ids = citations.get(item.slug) or []
        if not chunk_ids:
            continue
        item.chunk_ids = chunk_ids[:max_chunks]
        kept.append(item)
    return kept
