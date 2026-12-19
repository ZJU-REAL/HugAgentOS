"""Memory retrieval, graph projection and user management operations."""

from __future__ import annotations

import asyncio
import logging
import math
from datetime import datetime
from typing import Any, Callable, List, Optional

from core.infra.time import as_utc, utc_now
from core.memory.executor import run_effect
from core.memory.retrieval_types import MemoryRetrievalResult, RetrievedRelation, build_memory_item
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
        memory = backend._get_memory()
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
    try:
        from core.memory.pipeline import milvus_breaker
    except Exception:
        milvus_breaker = None  # type: ignore[assignment]

    async def _do_search() -> MemoryRetrievalResult:
        typed_relations = await _retrieve_graph_relations(
            user_id=user_id, workspace_id=workspace_id, query=query, limit=5,
        )
        if milvus_breaker is not None and milvus_breaker.is_open():
            logger.info("[MemoryService] milvus breaker open, serving L3 only")
            return MemoryRetrievalResult(relations=typed_relations, degraded=True, degrade_reason="breaker_open")

        search_filters: dict = {"user_id": user_id, **({"workspace_id": workspace_id} if workspace_id else {})}
        for attempt in range(2):
            loop = asyncio.get_running_loop()
            memory = await loop.run_in_executor(None, backend._get_memory)
            if memory is None:
                return MemoryRetrievalResult(relations=typed_relations, degraded=True, degrade_reason="store_unavailable")
            try:
                raw_res = await loop.run_in_executor(
                    None, lambda: memory.search(query, filters=search_filters, top_k=limit),
                )
                items = _extract_results(raw_res)
                filtered_items = []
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
                    filtered_items.append(m)

                from core.memory.weights import apply_overlay

                filtered_items = apply_overlay(filtered_items, user_id=user_id, workspace_id=workspace_id)
                recalled_count, filtered_count = len(items), len(filtered_items)
                typed_items = [
                    typed
                    for index, raw in enumerate(filtered_items[:5], start=1)
                    if (typed := build_memory_item(raw, rank=index, default_workspace=workspace_id)) is not None
                ]
                result = MemoryRetrievalResult(
                    items=tuple(typed_items), relations=typed_relations,
                    recalled_count=recalled_count, filtered_count=filtered_count,
                )
                logger.info("[MemoryService] 检索: user=%s ws=%s 召回 %d → 过滤后 %d", user_id, workspace_id, recalled_count, filtered_count)
                if milvus_breaker is not None:
                    milvus_breaker.record_success()
                _record_retrieval_refs(result, user_id=user_id, workspace_id=workspace_id)
                return result
            except Exception as exc:
                if _should_reset_and_retry(attempt, exc):
                    continue
                logger.warning("[MemoryService] 检索失败，降级为空: %s", exc)
                if milvus_breaker is not None:
                    milvus_breaker.record_failure()
                return MemoryRetrievalResult(relations=typed_relations, degraded=True, degrade_reason="search_failed")
        return MemoryRetrievalResult(relations=typed_relations, degraded=True, degrade_reason="retry_exhausted")

    if timeout_s is None:
        return await _do_search()
    try:
        return await asyncio.wait_for(_do_search(), timeout=timeout_s)
    except asyncio.TimeoutError:
        logger.warning("[MemoryService] 检索超时 (%.1fs) user=%s ws=%s", timeout_s, user_id, workspace_id)
        if milvus_breaker is not None:
            milvus_breaker.record_failure()
        return MemoryRetrievalResult.degraded_result("timeout")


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
            confidence=_safe_float(row.get("confidence")),
        )
        for index, row in enumerate(rows, start=1)
        if isinstance(row, dict) and row.get("source") and row.get("target")
    )


def _safe_float(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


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
