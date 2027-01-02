"""Idempotent procedural memory lookup, reinforcement and writes."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import timedelta
from functools import partial
from typing import Optional

from core.foundation.infra.concurrency.background import run_effect
from core.foundation.infra.time import utc_now
from core.memory.vector import client as backend
from core.memory.vector.entries import result_rows, scope_filters
from core.memory.vector.expiry import memory_entry_expired
from core.memory.vector.health import milvus_breaker
from core.memory.vector.pgvector import is_pgvector, receipt_rows

MEMORY_TYPE_PROCEDURAL = "procedural"

logger = logging.getLogger(__name__)


def _expiration_from_ttl(ttl_days: int) -> Optional[str]:
    if not ttl_days or ttl_days <= 0:
        return None
    return (utc_now().date() + timedelta(days=int(ttl_days))).isoformat()


async def find_similar_procedure(ctx, content: str) -> Optional[dict]:
    """Search L2 for an existing procedure near-duplicate to ``content``."""
    memory = await asyncio.to_thread(backend.get_memory)
    if memory is None:
        return None
    filters = scope_filters(ctx.effective_scope_user_id, ctx.workspace_id)
    try:
        result = await asyncio.to_thread(memory.search, content, filters=filters, top_k=3)
    except Exception as exc:
        logger.debug("[MemoryService] dedup search failed, treating as no match: %s", exc)
        return None

    threshold = backend.settings.memory.procedure_dedup_min_score
    best: Optional[dict] = None
    for m in result_rows(result):
        if not isinstance(m, dict) or memory_entry_expired(m):
            continue
        meta = m.get("metadata") or {}
        score = float(m.get("score") or 0.0)
        if meta.get("layer") != "L2" or score < threshold:
            continue
        if best is None or score > float(best.get("score") or 0.0):
            best = {
                "id": m.get("id"),
                "memory": m.get("memory") or m.get("text") or "",
                "score": score,
                "metadata": meta,
            }
    return best if best and best.get("id") else None


async def find_procedure_by_effect_id(ctx, effect_id: str) -> Optional[dict]:
    """Find the durable receipt left by an earlier outbox attempt; raises when it cannot be told."""
    if not backend.settings.memory.enabled or not effect_id:
        return None
    memory = await asyncio.to_thread(backend.get_memory)
    if memory is None:
        raise RuntimeError("memory store unavailable during idempotency lookup")
    store = getattr(memory, "vector_store", None)
    if is_pgvector(memory):
        lookup = partial(_pgvector_receipt, store)
    elif getattr(store, "client", None) is not None and getattr(store, "collection_name", None):
        lookup = partial(_milvus_receipt, store)
    else:
        lookup = partial(_listed_receipt, memory)
    try:
        return await run_effect(lookup, ctx.effective_scope_user_id, ctx.workspace_id, effect_id)
    except Exception as exc:
        raise RuntimeError("procedure idempotency lookup failed") from exc


def _pgvector_receipt(store, user_id: str, workspace_id: str, effect_id: str) -> Optional[dict]:
    rows = receipt_rows(store, user_id, workspace_id, effect_id)
    if not rows:
        return None
    meta = rows[0]["metadata"] or {}
    return {"id": rows[0]["id"], "memory": meta.get("data") or "", "metadata": meta}


def _milvus_receipt(store, user_id: str, workspace_id: str, effect_id: str) -> Optional[dict]:
    literal = json.dumps(effect_id, ensure_ascii=False)
    conditions = [f'(metadata["user_id"] == {json.dumps(user_id)})']
    if workspace_id:
        conditions.append(f'(metadata["workspace_id"] == {json.dumps(workspace_id)})')
    conditions.append(
        f'((metadata["outbox_effect_id"] == {literal}) '
        f'or json_contains(metadata["outbox_effect_ids"], {literal}))'
    )
    rows = store.client.query(
        collection_name=store.collection_name,
        filter=" and ".join(conditions),
        output_fields=["id", "metadata"],
        limit=5,
        consistency_level="Strong",
    )
    for item in rows if isinstance(rows, list) else []:
        if isinstance(item, dict):
            meta = item.get("metadata") or {}
            text = meta.get("data") or meta.get("memory") or ""
            return {"id": item.get("id"), "memory": text, "metadata": meta}
    return None


def _listed_receipt(memory, user_id: str, workspace_id: str, effect_id: str) -> Optional[dict]:
    """For a store that cannot be queried directly: look through what mem0 lists."""
    filters = scope_filters(user_id, workspace_id)
    exact = memory.get_all(filters={**filters, "outbox_effect_id": effect_id}, top_k=5)
    listed = memory.get_all(filters=filters, top_k=200)
    for item in [*result_rows(exact), *result_rows(listed)]:
        if not isinstance(item, dict):
            continue
        meta = item.get("metadata") or {}
        if meta.get("outbox_effect_id") == effect_id or effect_id in (
            meta.get("outbox_effect_ids") or []
        ):
            text = item.get("memory") or item.get("text") or ""
            return {"id": item.get("id"), "memory": text, "metadata": meta}
    return None


async def reinforce_procedure_entry(
    similar: dict,
    *,
    effect_id: Optional[str] = None,
    candidate_receipts: Optional[list[str]] = None,
) -> None:
    """Reinforce an already-stored procedure: bump seen_count, promote to strong, extend TTL."""
    memory_id, content = similar["id"], similar["memory"]
    memory = await asyncio.to_thread(backend.get_memory)
    if memory is None or not content:
        raise RuntimeError("procedure reinforcement failed")

    meta = similar.get("metadata") or {}
    seen = _int_or(meta.get("seen_count"), 1) + 1
    ttl = backend.settings.memory.procedure_ttl_days
    patch = {
        "seen_count": seen,
        "strength": "strong",
        "ttl_days": int(ttl),
        "last_reinforced_at": utc_now().isoformat(timespec="seconds"),
        "expiration_date": _expiration_from_ttl(ttl),
    }
    if effect_id:
        stored = list(meta.get("outbox_effect_ids") or [])
        if meta.get("outbox_effect_id") == effect_id or effect_id in stored:
            return
        # Only receipts of the candidate being written are still needed.
        candidate_id = effect_id.rpartition(":")[0]
        receipts = [
            receipt
            for receipt in dict.fromkeys(
                str(item) for item in (*stored, *(candidate_receipts or []), effect_id)
            )
            if receipt.rpartition(":")[0] == candidate_id
        ]
        patch["outbox_effect_id"] = effect_id
        patch["outbox_effect_ids"] = receipts
    await run_effect(lambda: memory.update(memory_id, content, metadata={**meta, **patch}))
    logger.info("[MemoryService] procedure reinforced id=%s seen=%d", memory_id, seen)


def _int_or(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


async def save_procedure_entry(
    *,
    ctx,
    content: str,
    ttl_days: int = 365,
    sanitizer_hits: Optional[list] = None,
    memory_meta: Optional[dict] = None,
) -> str:
    """Write one procedure verbatim into L2 vector store and return its memory id."""
    details = memory_meta or {}
    metadata = {
        "layer": "L2",
        "workspace_id": ctx.workspace_id,
        "source": "procedural_extractor",
        "tags": ["procedure"],
        "confidentiality": "internal",
        "ttl_days": int(ttl_days),
        "evidence": (details.get("why") or "")[:120],
        "sanitizer_hits": sanitizer_hits or [],
        "memory_type": MEMORY_TYPE_PROCEDURAL,
        **{k: v for k, v in details.items() if v not in (None, "")},
        "author_user_id": ctx.user_id,
        "expiration_date": _expiration_from_ttl(ttl_days),
    }
    messages = [{"role": "assistant", "content": content}]
    try:
        result = await backend.call_store(
            lambda memory: memory.add(
                messages, user_id=ctx.effective_scope_user_id, metadata=metadata, infer=False
            ),
            run=run_effect,
        )
    except Exception as exc:
        failure = exc.cause if isinstance(exc, backend.StoreUnavailable) else exc
        if failure is not None:
            logger.warning("[MemoryService] save_procedure_entry failed: %s", failure)
        if failure is None or backend.is_connection_error(failure):
            milvus_breaker.record_failure()
        raise
    milvus_breaker.record_success()
    memory_id = _added_memory_id(result)
    if memory_id is None:
        raise RuntimeError("procedure writer returned no memory id")
    logger.debug(
        "[MemoryService] procedure saved user=%s ws=%s id=%s",
        ctx.user_id,
        ctx.workspace_id,
        memory_id,
    )
    return memory_id


def _added_memory_id(result) -> Optional[str]:
    """Pull the created id out of mem0's ``add()`` return value."""
    for row in result_rows(result):
        if not isinstance(row, dict) or str(row.get("event") or "ADD").upper() == "DELETE":
            continue
        if memory_id := (row.get("id") or row.get("memory_id")):
            return str(memory_id)
    return None
