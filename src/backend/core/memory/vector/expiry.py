"""L2 expiry policy and bounded physical removal of expired memories.

mem0 stores expiration_date as ordinary metadata. Public L2 reads enforce
expiry immediately; the daily sweep only reclaims storage. Legacy ttl_days
rows fall back to their update/create timestamp. Invalid dates never trigger
physical deletion. Durable effect receipts remain readable after expiry.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta
from typing import Iterable, Optional

from core.foundation.config.settings import settings
from core.foundation.infra.time import as_utc, utc_now
from core.memory.vector import client as backend
from core.memory.vector.pgvector import expiry_candidates, is_pgvector
from core.memory.vector.rebuild import drop_replaced_collection, iterate_rows

logger = logging.getLogger(__name__)

# Deletions are bounded per run: a sweep is a hygiene pass, not a migration. What a run
# leaves, the next night's run removes — expired entries are already hidden from
# retrieval either way, so physical deletion has no urgency.
DEFAULT_SCAN_LIMIT = 5000


def entry_expiry_date(payload: dict) -> Optional[date]:
    """The date this entry stops being valid, or None if it never expires.

    ``expiration_date`` (YYYY-MM-DD metadata) wins; legacy entries fall back to
    ``updated_at``/``created_at`` + ``ttl_days``. Unparseable data means "no
    expiry" — a sweeper must never delete on a guess.
    """
    if not isinstance(payload, dict):
        return None

    exp = payload.get("expiration_date")
    if exp:
        try:
            return date.fromisoformat(str(exp)[:10])
        except ValueError:
            pass

    ttl_days = payload.get("ttl_days")
    try:
        ttl = int(ttl_days)
    except (TypeError, ValueError):
        return None
    if ttl <= 0:
        return None

    stamp = payload.get("updated_at") or payload.get("created_at")
    if not stamp:
        return None
    try:
        base = as_utc(datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))).date()
    except ValueError:
        return None
    return base + timedelta(days=ttl)


def memory_entry_expired(item: dict) -> bool:
    """Evaluate a mem0 result or raw payload using the same UTC expiry policy."""
    if not isinstance(item, dict):
        return False
    payload = {**item, **(item.get("metadata") or {})}
    expiry = entry_expiry_date(payload)
    return expiry is not None and expiry <= utc_now().date()


def _expired_in(batches: Iterable[list], today: date, limit: int) -> tuple[int, list[str]]:
    """Rows read, and the ids of up to ``limit`` of them that have expired."""
    scanned, expired = 0, []
    for batch in batches:
        for row in batch or []:
            scanned += 1
            expiry = entry_expiry_date(row.get("metadata") or {})
            if expiry is not None and expiry <= today and row.get("id"):
                expired.append(str(row["id"]))
        if len(expired) >= limit:
            break
    return scanned, expired[:limit]


def _expired_in_milvus(store, today: date, limit: int) -> tuple[int, list[str]]:
    """Read every L2 row: a capped query kept returning the same unexpired ones."""

    drop_replaced_collection(store.client)
    return _expired_in(
        iterate_rows(store.client, store.collection_name, filter='metadata["layer"] == "L2"'),
        today,
        limit,
    )


async def sweep_expired_memories(scan_limit: int = DEFAULT_SCAN_LIMIT) -> dict:
    """Delete expired L2 entries. Returns ``{"scanned", "expired", "deleted"}``.

    Never raises: every failure degrades to "swept nothing tonight", which the
    next run retries. Expired-but-not-yet-deleted entries are already invisible
    to retrieval, so nothing depends on this succeeding promptly.
    """
    stats = {"scanned": 0, "expired": 0, "deleted": 0}
    if not settings.memory.enabled:
        return stats

    memory = await asyncio.to_thread(backend.get_memory)
    if memory is None:
        return stats

    # Candidate rows straight from the store: the metadata JSON field carries the
    # whole mem0 payload. Scoped to L2 — L1 lives in the DB profile and TASK in
    # chat metadata; neither is swept here.
    today = utc_now().date()
    try:
        if is_pgvector(memory):
            rows = await asyncio.to_thread(
                expiry_candidates, memory.vector_store, scan_limit, today.isoformat()
            )
            stats["scanned"], expired_ids = _expired_in([rows], today, scan_limit)
        else:
            stats["scanned"], expired_ids = await asyncio.to_thread(
                _expired_in_milvus, memory.vector_store, today, scan_limit
            )
    except Exception as exc:
        logger.warning("[memory-ttl] candidate query failed: %s", exc)
        return stats

    stats["expired"] = len(expired_ids)

    for memory_id in expired_ids:
        try:
            await asyncio.to_thread(memory.delete, memory_id)
            stats["deleted"] += 1
        except Exception as exc:
            logger.warning("[memory-ttl] delete failed id=%s: %s", memory_id, exc)

    if stats["expired"]:
        logger.info(
            "[memory-ttl] sweep: scanned=%d expired=%d deleted=%d",
            stats["scanned"],
            stats["expired"],
            stats["deleted"],
        )
    return stats
