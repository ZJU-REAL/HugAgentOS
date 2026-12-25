"""Memory retrieval, graph projection and user management operations."""

from __future__ import annotations

import asyncio
import logging
import math
from dataclasses import replace
from datetime import datetime
from typing import Any, Callable, List, Optional

from core.db.threads import run_db
from core.infra.time import as_utc, utc_now
from core.memory.executor import run_effect
from core.memory.retrieval_types import (
    MemoryRetrievalResult,
    RetrievedRelation,
    _float_or,
    build_memory_item,
)
from core.memory.ttl_sweeper import memory_entry_expired

from . import backend

logger = logging.getLogger(__name__)


def _extract_results(result: Any) -> list:
    items = result.get("results", []) if isinstance(result, dict) else result
    return items if isinstance(items, list) else []


def _should_reset_and_retry(attempt: int, exc: Exception) -> bool:
    if attempt == 0 and (backend._is_connection_error(exc) or backend._is_auth_error(exc)):
        logger.warning("[MemoryService] Milvus 连接断开，正在重置并重试: %s", exc)
        backend._reset_memory()
        return True
    return False


async def _run_mem0_with_retry(
    op: Callable[[Any], Any],
    *,
    fail_label: str,
    default: Any,
    use_effect: bool = False,
    strict: bool = False,
) -> Any:
    for attempt in range(2):
        # The first call builds the store clients over the network.
        memory = await run_db(backend._get_memory)
        if memory is None:
            if strict:
                raise RuntimeError("memory store unavailable")
            return default
        try:
            if use_effect:
                return await run_effect(lambda: op(memory))
            return await asyncio.get_running_loop().run_in_executor(None, lambda: op(memory))
        except Exception as exc:
            if _should_reset_and_retry(attempt, exc):
                continue
            logger.warning("[MemoryService] %s失败: %s", fail_label, exc)
            if strict:
                raise
            return default
    return default


async def retrieve_memories(
    user_id: str,
    query: str,
    limit: int = 10,
    min_score: float = 0.4,
    *,
    workspace_id: str = "default",
    allowed_levels: tuple = ("public", "internal", "sensitive"),
    timeout_s: Optional[float] = None,
) -> str:
    """Text projection of :func:`retrieve_memories_structured`."""
    result = await retrieve_memories_structured(
        user_id, query, limit, min_score,
        workspace_id=workspace_id, allowed_levels=allowed_levels, timeout_s=timeout_s,
    )
    return result.to_text()


async def retrieve_memories_structured(
    user_id: str,
    query: str,
    limit: int = 10,
    min_score: float = 0.4,
    *,
    workspace_id: str = "default",
    allowed_levels: tuple = ("public", "internal", "sensitive"),
    timeout_s: Optional[float] = None,
) -> MemoryRetrievalResult:
    """Search mem0 L2 + Neo4j L3 with filtering, time-decay, overlay, timeout, and circuit breaker."""
    if not backend.settings.memory.enabled or not user_id:
        return MemoryRetrievalResult.degraded_result("disabled")
    search = _search_layers(
        user_id, query, limit, min_score, workspace_id=workspace_id, allowed_levels=allowed_levels
    )
    if timeout_s is None:
        return await search
    try:
        return await asyncio.wait_for(search, timeout=timeout_s)
    except asyncio.TimeoutError:
        from core.memory.pipeline import milvus_breaker

        logger.warning("[MemoryService] 检索超时 (%.1fs) user=%s ws=%s", timeout_s, user_id, workspace_id)
        milvus_breaker.record_failure()
        return MemoryRetrievalResult.degraded_result("timeout")


async def _search_layers(
    user_id: str, query: str, limit: int, min_score: float, *, workspace_id: str, allowed_levels: tuple,
) -> MemoryRetrievalResult:
    """Search L2 and L3 at the same time: the slower one is the whole wait."""
    graph = asyncio.create_task(
        _retrieve_graph_relations(user_id=user_id, workspace_id=workspace_id, query=query, limit=5)
    )
    try:
        facts = await _search_facts(
            user_id, query, limit, min_score, workspace_id=workspace_id, allowed_levels=allowed_levels
        )
        result = replace(facts, relations=await graph)
    finally:
        graph.cancel()
    if not result.degraded:
        await run_db(_record_retrieval_refs, result, user_id=user_id, workspace_id=workspace_id)
    return result


async def _search_facts(
    user_id: str, query: str, limit: int, min_score: float, *, workspace_id: str, allowed_levels: tuple,
) -> MemoryRetrievalResult:
    """L2 facts of one retrieval; degraded when the vector store cannot answer."""
    from core.memory.pipeline import milvus_breaker

    if milvus_breaker.is_open():
        logger.info("[MemoryService] milvus breaker open, serving L3 only")
        return MemoryRetrievalResult.degraded_result("breaker_open")

    search_filters: dict = {"user_id": user_id, **({"workspace_id": workspace_id} if workspace_id else {})}

    def search_and_rank(memory) -> MemoryRetrievalResult:
        raw = memory.search(query, filters=search_filters, top_k=limit)
        return _rank_facts(
            _extract_results(raw), user_id=user_id, workspace_id=workspace_id,
            allowed_levels=allowed_levels, min_score=min_score,
        )

    loop = asyncio.get_running_loop()
    for attempt in range(2):
        memory = await loop.run_in_executor(None, backend._get_memory)
        if memory is None:
            return MemoryRetrievalResult.degraded_result("store_unavailable")
        try:
            result = await loop.run_in_executor(None, search_and_rank, memory)
        except Exception as exc:
            if _should_reset_and_retry(attempt, exc):
                continue
            logger.warning("[MemoryService] 检索失败，降级为空: %s", exc)
            milvus_breaker.record_failure()
            return MemoryRetrievalResult.degraded_result("search_failed")
        milvus_breaker.record_success()
        return result
    return MemoryRetrievalResult.degraded_result("retry_exhausted")


def _rank_facts(
    items: list, *, user_id: str, workspace_id: str, allowed_levels: tuple, min_score: float,
) -> MemoryRetrievalResult:
    """Filter and weight what the store returned. Blocking: the overlay may be read from the database."""
    from core.memory.weights import apply_overlay

    kept = []
    for m in items:
        if not isinstance(m, dict) or memory_entry_expired(m):
            continue
        meta = m.get("metadata") or {}
        item_ws = meta.get("workspace_id")
        if item_ws and item_ws != workspace_id:
            continue
        item_conf = meta.get("confidentiality")
        if item_conf and item_conf not in allowed_levels:
            continue
        score = m.get("score", 1.0)
        if score < min_score:
            continue
        m["_adjusted_score"] = _apply_time_decay(m, score)
        kept.append(m)
    kept = apply_overlay(kept, user_id=user_id, workspace_id=workspace_id)
    logger.info("[MemoryService] 检索: user=%s ws=%s 召回 %d → 过滤后 %d", user_id, workspace_id, len(items), len(kept))
    return MemoryRetrievalResult(
        items=tuple(
            typed
            for index, raw in enumerate(kept[:5], start=1)
            if (typed := build_memory_item(raw, rank=index, default_workspace=workspace_id)) is not None
        ),
        recalled_count=len(items),
        filtered_count=len(kept),
    )


def _record_retrieval_refs(result: MemoryRetrievalResult, *, user_id: str, workspace_id: str) -> None:
    """Best-effort shadow-mapping upsert; never affects retrieval."""
    if result.is_empty:
        return
    try:
        from core.memory.ref_shadow import record_retrieved_refs

        record_retrieved_refs(result, user_id=user_id, workspace_id=workspace_id)
    except Exception as exc:  # pragma: no cover
        logger.debug("[MemoryService] ref shadow upsert skipped: %s", exc)


async def _retrieve_graph_relations(
    *, user_id: str, workspace_id: str, query: str, limit: int,
) -> tuple[RetrievedRelation, ...]:
    """Best-effort L3 lookup, independent from the Milvus health state."""
    if not backend.settings.memory.graph_enabled:
        return ()
    try:
        from core.memory.graph import search_graph_relations

        rows = await search_graph_relations(user_id, query, workspace_id=workspace_id, limit=limit)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[MemoryService] graph retrieval failed: %s", exc)
        return ()
    return tuple(
        RetrievedRelation(
            source=str(row.get("source") or ""),
            relationship=str(row.get("relationship") or row.get("predicate") or ""),
            target=str(row.get("target") or ""),
            rank=index,
            workspace_id=workspace_id,
            relation_id=str(row.get("relation_id") or ""),
            predicate=str(row.get("predicate") or ""),
            confidence=_float_or(row.get("confidence"), 0.0),
        )
        for index, row in enumerate(rows, start=1)
        if isinstance(row, dict) and row.get("source") and row.get("target")
    )


def _apply_time_decay(item: dict, base_score: float) -> float:
    """Weight newer memories higher (half-life ~70 days)."""
    updated_at = item.get("updated_at") or item.get("created_at") or ""
    if not updated_at:
        return base_score
    try:
        if isinstance(updated_at, str):
            dt = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
        elif isinstance(updated_at, datetime):
            dt = updated_at
        else:
            return base_score
        age_days = max(0, (utc_now() - as_utc(dt)).days)
        return base_score * (0.7 + 0.3 * math.exp(-0.01 * age_days))
    except Exception:
        return base_score


async def get_all_memories(
    user_id: str, workspace_id: Optional[str] = None, top_k: int = 200,
) -> List[dict]:
    """Get all non-expired memory entries for a user under a given workspace."""
    if not backend.settings.memory.enabled or not user_id:
        return []
    filters: dict = {"user_id": user_id, **({"workspace_id": workspace_id} if workspace_id else {})}
    return await _run_mem0_with_retry(
        lambda mem: [i for i in _extract_results(mem.get_all(filters=filters, top_k=top_k)) if isinstance(i, dict) and not memory_entry_expired(i)],
        fail_label="获取记忆列表",
        default=[],
    )


async def update_memory(memory_id: str, content: str, *, strict: bool = False) -> bool:
    """Rewrite one memory's text in place, keeping its id and metadata."""
    if not memory_id or not (content or "").strip():
        if strict:
            raise ValueError("memory_id and content are required")
        return False

    def _rewrite(mem) -> bool:
        current = mem.get(memory_id)
        if not current:
            raise ValueError("memory not found")
        mem.update(memory_id, content.strip(), metadata=dict(current.get("metadata") or {}))
        return True

    return await _run_mem0_with_retry(_rewrite, fail_label="单条更新", default=False, use_effect=True, strict=strict)


async def delete_memory(memory_id: str) -> bool:
    """Delete a single memory entry."""
    return await _run_mem0_with_retry(
        lambda mem: (mem.delete(memory_id), True)[1], fail_label="单条删除", default=False,
    )


async def delete_all_memories(user_id: str) -> bool:
    """Clear all memories of a user."""
    if not backend.settings.memory.enabled or not user_id:
        return False
    return await _run_mem0_with_retry(
        lambda mem: (mem.delete_all(user_id=user_id), True)[1], fail_label="批量删除", default=False,
    )
