"""Idempotent procedural memory lookup, reinforcement and writes."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import timedelta
from typing import Optional

from core.infra.time import utc_now
from core.memory.context import Confidentiality
from core.memory.executor import run_effect
from core.memory.ttl_sweeper import memory_entry_expired

from . import backend

MEMORY_TYPE_PROCEDURAL = "procedural"

logger = logging.getLogger(__name__)


def _expiration_from_ttl(ttl_days: int) -> Optional[str]:
    if not ttl_days or ttl_days <= 0:
        return None
    return (utc_now().date() + timedelta(days=int(ttl_days))).isoformat()


def _scope_filters(ctx) -> dict:
    filters: dict = {"user_id": ctx.effective_scope_user_id}
    if ctx.workspace_id:
        filters["workspace_id"] = ctx.workspace_id
    return filters


def _extract_list(result) -> list:
    items = result.get("results", []) if isinstance(result, dict) else result
    return items if isinstance(items, list) else []


async def find_similar_procedure(ctx, content: str, *, min_score: Optional[float] = None) -> Optional[dict]:
    """Search L2 for an existing procedure near-duplicate to ``content``."""
    if not backend.settings.memory.enabled or not content or not ctx or not ctx.user_id:
        return None
    threshold = min_score if min_score is not None else backend.settings.memory.procedure_dedup_min_score
    loop = asyncio.get_running_loop()
    memory = await loop.run_in_executor(None, backend._get_memory)
    if memory is None:
        return None
    search_filters = _scope_filters(ctx)
    try:
        result = await loop.run_in_executor(None, lambda: memory.search(content, filters=search_filters, top_k=3))
    except Exception as exc:
        logger.debug("[MemoryService] dedup search failed, treating as no match: %s", exc)
        return None

    best: Optional[dict] = None
    for m in _extract_list(result):
        if not isinstance(m, dict) or memory_entry_expired(m):
            continue
        meta = m.get("metadata") or {}
        score = float(m.get("score") or 0.0)
        if meta.get("layer") != "L2" or score < threshold:
            continue
        if best is None or score > float(best.get("score") or 0.0):
            best = {"id": m.get("id"), "memory": m.get("memory") or m.get("text") or "", "score": score, "metadata": meta}
    return best if best and best.get("id") else None


async def find_procedure_by_effect_id(ctx, effect_id: str, *, strict: bool = False) -> Optional[dict]:
    """Find the durable receipt left by an earlier outbox attempt."""
    if not backend.settings.memory.enabled or not effect_id or not ctx or not ctx.user_id:
        return None
    loop = asyncio.get_running_loop()
    memory = await loop.run_in_executor(None, backend._get_memory)
    if memory is None:
        if strict:
            raise RuntimeError("memory store unavailable during idempotency lookup")
        return None
    filters = _scope_filters(ctx)
    vector_store = getattr(memory, "vector_store", None)
    from core.memory.pgvector_store import is_pgvector, receipt_rows

    if is_pgvector(memory):
        try:
            rows = await run_effect(receipt_rows, vector_store, ctx.effective_scope_user_id, ctx.workspace_id, effect_id)
        except Exception as exc:
            if strict:
                raise RuntimeError("procedure idempotency lookup failed") from exc
            logger.debug("[MemoryService] exact PG effect lookup failed: %s", type(exc).__name__)
            return None
        if not rows:
            return None
        meta = rows[0]["metadata"] or {}
        return {"id": rows[0]["id"], "memory": meta.get("data") or "", "metadata": meta}

    client = getattr(vector_store, "client", None)
    collection_name = getattr(vector_store, "collection_name", None)
    if client is not None and collection_name:
        literal = json.dumps(effect_id, ensure_ascii=False)
        scope_parts = [f'(metadata["user_id"] == {json.dumps(ctx.effective_scope_user_id)})']
        if ctx.workspace_id:
            scope_parts.append(f'(metadata["workspace_id"] == {json.dumps(ctx.workspace_id)})')
        receipt_filter = f'((metadata["outbox_effect_id"] == {literal}) or json_contains(metadata["outbox_effect_ids"], {literal}))'
        try:
            rows = await run_effect(
                client.query, collection_name=collection_name,
                filter=" and ".join([*scope_parts, receipt_filter]),
                output_fields=["id", "metadata"], limit=5, consistency_level="Strong",
            )
        except Exception as exc:
            if strict:
                raise RuntimeError("procedure idempotency lookup failed") from exc
            logger.debug("[MemoryService] exact effect lookup failed: %s", exc)
            return None
        for item in rows if isinstance(rows, list) else []:
            if isinstance(item, dict):
                meta = item.get("metadata") or {}
                return {"id": item.get("id"), "memory": meta.get("data") or meta.get("memory") or "", "metadata": meta}
        return None

    try:
        exact_filters = {**filters, "outbox_effect_id": effect_id}
        exact_result = await loop.run_in_executor(None, lambda: memory.get_all(filters=exact_filters, top_k=5))
        result = await loop.run_in_executor(None, lambda: memory.get_all(filters=filters, top_k=200))
    except Exception as exc:
        if strict:
            raise RuntimeError("procedure idempotency lookup failed") from exc
        logger.debug("[MemoryService] effect lookup failed: %s", exc)
        return None
    for item in [*_extract_list(exact_result), *_extract_list(result)]:
        if not isinstance(item, dict):
            continue
        meta = item.get("metadata") or {}
        if meta.get("outbox_effect_id") == effect_id or effect_id in (meta.get("outbox_effect_ids") or []):
            return {"id": item.get("id"), "memory": item.get("memory") or item.get("text") or "", "metadata": meta}
    return None


async def reinforce_procedure_entry(
    similar: dict,
    *,
    strength: str = "weak",
    effect_id: Optional[str] = None,
    candidate_receipts: Optional[list[str]] = None,
) -> bool:
    """Reinforce an already-stored procedure: bump seen_count, promote to strong, extend TTL."""
    memory_id = similar.get("id")
    content = similar.get("memory") or similar.get("text") or ""
    if not memory_id or not content:
        return False
    memory = await asyncio.get_running_loop().run_in_executor(None, backend._get_memory)
    if memory is None:
        return False

    meta = similar.get("metadata") or {}
    seen = _int_or(meta.get("seen_count"), 1) + 1
    ttl = backend.settings.memory.procedure_ttl_days
    patch = {
        "seen_count": seen, "strength": "strong", "ttl_days": int(ttl),
        "last_reinforced_at": utc_now().isoformat(timespec="seconds"),
        "expiration_date": _expiration_from_ttl(ttl),
    }
    if effect_id:
        receipts = list(meta.get("outbox_effect_ids") or [])
        if meta.get("outbox_effect_id") == effect_id or effect_id in receipts:
            return True
        candidate_id, _, _ = effect_id.rpartition(":")
        receipts = [r for r in receipts if isinstance(r, str) and r.rpartition(":")[0] == candidate_id]
        for receipt in [*(candidate_receipts or []), effect_id]:
            if isinstance(receipt, str) and receipt.rpartition(":")[0] == candidate_id and receipt not in receipts:
                receipts.append(receipt)
        patch["outbox_effect_id"] = effect_id
        patch["outbox_effect_ids"] = receipts
    try:
        await run_effect(lambda: memory.update(memory_id, content, metadata={**meta, **patch}))
        logger.info("[MemoryService] procedure reinforced id=%s seen=%d (stated as %s)", memory_id, seen, strength)
        return True
    except Exception as exc:
        logger.warning("[MemoryService] reinforce failed id=%s: %s", memory_id, exc)
        return False


def _int_or(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


async def save_procedure_entry(
    *,
    ctx,
    content: str,
    source: str = "conversation",
    tags: Optional[list] = None,
    confidentiality: Confidentiality = "internal",
    ttl_days: int = 365,
    evidence: str = "",
    sanitizer_hits: Optional[list] = None,
    memory_meta: Optional[dict] = None,
) -> Optional[str]:
    """Write one procedure verbatim into L2 vector store and return its memory id."""
    if not backend.settings.memory.enabled or not content or not ctx or not ctx.user_id:
        return None
    try:
        from core.memory.pipeline import milvus_breaker
    except Exception:
        milvus_breaker = None  # type: ignore[assignment]

    loop = asyncio.get_running_loop()
    memory = await loop.run_in_executor(None, backend._get_memory)
    if memory is None:
        if milvus_breaker is not None:
            milvus_breaker.record_failure()
        return None

    metadata = {
        "layer": "L2",
        "workspace_id": ctx.workspace_id,
        "source": source,
        "tags": tags or [],
        "confidentiality": confidentiality,
        "ttl_days": int(ttl_days),
        "evidence": (evidence or "")[:120],
        "sanitizer_hits": sanitizer_hits or [],
        "memory_type": MEMORY_TYPE_PROCEDURAL,
        **{k: v for k, v in (memory_meta or {}).items() if v not in (None, "")},
        "author_user_id": ctx.user_id,
        "expiration_date": _expiration_from_ttl(ttl_days),
    }
    mem0_user_id = ctx.effective_scope_user_id
    messages = [{"role": "assistant", "content": content}]

    for attempt in range(2):
        try:
            result = await run_effect(lambda: memory.add(messages, user_id=mem0_user_id, metadata=metadata, infer=False))
            if milvus_breaker is not None:
                milvus_breaker.record_success()
            memory_id = _added_memory_id(result)
            logger.debug("[MemoryService] procedure saved user=%s ws=%s id=%s", ctx.user_id, ctx.workspace_id, memory_id)
            return memory_id
        except Exception as exc:
            if attempt == 0 and (backend._is_connection_error(exc) or backend._is_auth_error(exc)):
                logger.warning("[MemoryService] mem0 instance looks stale, resetting for retry: %s", exc)
                backend._reset_memory()
                memory = await loop.run_in_executor(None, backend._get_memory)
                if memory is not None:
                    continue
            logger.warning("[MemoryService] save_procedure_entry failed: %s", exc)
            if milvus_breaker is not None and backend._is_connection_error(exc):
                milvus_breaker.record_failure()
            return None
    return None


def _added_memory_id(result) -> Optional[str]:
    """Pull the created id out of mem0's ``add()`` return value."""
    for row in _extract_list(result):
        if not isinstance(row, dict) or str(row.get("event") or "ADD").upper() == "DELETE":
            continue
        if memory_id := (row.get("id") or row.get("memory_id")):
            return str(memory_id)
    return None
