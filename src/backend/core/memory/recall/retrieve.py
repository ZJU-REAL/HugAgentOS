"""Recall for one question: L2 procedures and L3 relations, searched at the same time.

The vector store is asked through :func:`core.memory.vector.client.call_store`, the graph through
``core.memory.graph.store``. Whatever fails answers "nothing" and is reported as degraded: recall
sits on the user's critical path and never raises.
"""

from __future__ import annotations

import asyncio
import logging
import math
from dataclasses import dataclass, replace
from datetime import datetime

from core.foundation.db.threads import run_db
from core.foundation.infra.time import as_utc, utc_now
from core.memory.graph import store as graph_store
from core.memory.recall.ref_shadow import record_retrieved_refs
from core.memory.recall.types import (
    MemoryRetrievalResult,
    RetrievedRelation,
    build_memory_item,
    float_or,
)
from core.memory.recall.weights import apply_overlay
from core.memory.vector import client as backend
from core.memory.vector import health
from core.memory.vector.entries import result_rows, scope_filters
from core.memory.vector.expiry import memory_entry_expired

logger = logging.getLogger(__name__)

_CANDIDATES = 10  # asked of the vector store
_INJECTED = 5  # of each layer, what reaches the prompt
_MIN_SCORE = 0.4
_READABLE_LEVELS = ("public", "internal", "sensitive")


@dataclass(frozen=True)
class _Question:
    user_id: str
    text: str
    workspace_id: str


async def retrieve_memories_structured(
    user_id: str, query: str, *, workspace_id: str = "default"
) -> MemoryRetrievalResult:
    """What is remembered about ``query``; the slower of the two layers is the whole wait."""
    if not backend.settings.memory.enabled or not user_id:
        return MemoryRetrievalResult.degraded_result("disabled")
    question = _Question(user_id, query, workspace_id)
    graph = asyncio.create_task(_search_relations(question))
    try:
        facts = await _search_facts(question)
        result = replace(facts, relations=await graph)
    finally:
        graph.cancel()
    if not result.degraded:
        await run_db(record_retrieved_refs, result, user_id=user_id, workspace_id=workspace_id)
    return result


async def _search_facts(question: _Question) -> MemoryRetrievalResult:
    """The L2 half; degraded when the vector store cannot answer."""
    breaker = health.milvus_breaker
    if breaker.is_open():
        logger.info("[MemoryService] milvus breaker open, serving L3 only")
        return MemoryRetrievalResult.degraded_result("breaker_open")

    filters = scope_filters(question.user_id, question.workspace_id)

    def search_and_rank(memory) -> MemoryRetrievalResult:
        raw = memory.search(question.text, filters=filters, top_k=_CANDIDATES)
        return _rank_facts(result_rows(raw), question)

    try:
        result = await backend.call_store(search_and_rank)
    except backend.StoreUnavailable:
        return MemoryRetrievalResult.degraded_result("store_unavailable")
    except Exception as exc:
        logger.warning("[MemoryService] 检索失败，降级为空: %s", exc)
        breaker.record_failure()
        return MemoryRetrievalResult.degraded_result("search_failed")
    breaker.record_success()
    return result


def _rank_facts(items: list, question: _Question) -> MemoryRetrievalResult:
    """Filter and weight what the store returned. Blocking: the overlay may be read from the database."""
    workspace_id = question.workspace_id
    kept = []
    for m in items:
        if not isinstance(m, dict) or memory_entry_expired(m):
            continue
        meta = m.get("metadata") or {}
        if meta.get("workspace_id") not in (None, "", workspace_id):
            continue
        if meta.get("confidentiality") not in (None, "", *_READABLE_LEVELS):
            continue
        score = m.get("score", 1.0)
        if score < _MIN_SCORE:
            continue
        m["_adjusted_score"] = _apply_time_decay(m, score)
        kept.append(m)
    kept = apply_overlay(kept, user_id=question.user_id, workspace_id=workspace_id)
    logger.info(
        "[MemoryService] 检索: user=%s ws=%s 召回 %d → 过滤后 %d",
        question.user_id,
        workspace_id,
        len(items),
        len(kept),
    )
    return MemoryRetrievalResult(
        items=tuple(
            build_memory_item(raw, rank=index, default_workspace=workspace_id)
            for index, raw in enumerate(kept[:_INJECTED], start=1)
        ),
        recalled_count=len(items),
        filtered_count=len(kept),
    )


def _apply_time_decay(item: dict, base_score: float) -> float:
    """Weight newer memories higher (half-life ~70 days)."""
    updated_at = item.get("updated_at") or item.get("created_at")
    try:
        if isinstance(updated_at, str):
            updated_at = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
        if not isinstance(updated_at, datetime):
            return base_score
        age_days = max(0, (utc_now() - as_utc(updated_at)).days)
        return base_score * (0.7 + 0.3 * math.exp(-0.01 * age_days))
    except Exception:
        return base_score


async def _search_relations(question: _Question) -> tuple[RetrievedRelation, ...]:
    """The L3 half, independent from the health of the vector store."""
    if not backend.settings.memory.graph_enabled:
        return ()
    try:
        rows = await graph_store.search_graph_relations(
            question.user_id, question.text, workspace_id=question.workspace_id, limit=_INJECTED
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("[MemoryService] graph retrieval failed: %s", exc)
        return ()
    return tuple(
        RetrievedRelation(
            source=str(row.get("source") or ""),
            relationship=str(row.get("relationship") or row.get("predicate") or ""),
            target=str(row.get("target") or ""),
            rank=index,
            workspace_id=question.workspace_id,
            relation_id=str(row.get("relation_id") or ""),
            predicate=str(row.get("predicate") or ""),
            confidence=float_or(row.get("confidence"), 0.0),
        )
        for index, row in enumerate(rows, start=1)
        if isinstance(row, dict) and row.get("source") and row.get("target")
    )
