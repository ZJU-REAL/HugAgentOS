"""Unified entry point for memory operation auditing.

All read/write operations across the L1 / L2 / L3 / session layers should go
through `record()` or `record_batch()` to write to the `memory_audit` table.
Failures do not bubble up; they only emit a warning (auditing must not block
the main flow).

Toggle: `MEMORY_AUDIT_ENABLED` env (default true). Forced on for government /
financial scenarios.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from typing import Iterable, Literal, Optional

from core.foundation.config.settings import settings
from core.foundation.db import engine as db_engine
from core.foundation.db.threads import off_loop
from core.memory import edition
from core.memory.context import MemoryContext

logger = logging.getLogger(__name__)


Action = Literal["read", "write", "update", "delete", "write_rejected", "forget"]
Layer = Literal["L1", "L2", "L3", "session", "batch"]


def _enabled() -> bool:
    return settings.memory.enabled and edition.audit_enabled()


def _content_hash(content: Optional[str]) -> Optional[str]:
    if content is None:
        return None
    return hashlib.sha256(content.encode("utf-8", errors="replace")).hexdigest()


def _row(ctx: MemoryContext, entry: dict) -> dict:
    return {
        "actor": ctx.effective_actor,
        "action": entry["action"],
        "layer": entry["layer"],
        "memory_id": entry.get("memory_id"),
        "workspace_id": ctx.workspace_id,
        "user_id": ctx.user_id,
        "chat_id": ctx.chat_id,
        "confidentiality": entry.get("confidentiality") or ctx.confidentiality,
        "content_hash": _content_hash(entry.get("content")),
        "reason": entry.get("reason"),
    }


def record_sync(
    ctx: MemoryContext,
    action: Action,
    layer: Layer,
    *,
    memory_id: Optional[str] = None,
    content: Optional[str] = None,
    reason: Optional[str] = None,
) -> None:
    """Write one audit record. Blocking; failures do not bubble up.

    content is used only to compute the hash; the original text is never written to the table.
    """
    if not _enabled():
        return
    entry = {
        "action": action,
        "layer": layer,
        "memory_id": memory_id,
        "content": content,
        "reason": reason,
        "confidentiality": ctx.confidentiality or "unknown",
    }
    try:
        _insert([_row(ctx, entry)])
    except Exception as exc:
        logger.warning("[memory_audit] record failed: %s", exc)


record = off_loop(record_sync)


async def record_batch(ctx: MemoryContext, entries: Iterable[dict]) -> None:
    """Batch-write audit records; each entry must contain `action` / `layer`, other fields optional."""
    if not _enabled():
        return
    rows = [_row(ctx, entry) for entry in entries]
    if not rows:
        return
    try:
        await asyncio.to_thread(_insert, rows)
    except Exception as exc:
        logger.warning("[memory_audit] record_batch failed (%d rows): %s", len(rows), exc)


def _insert(rows: list[dict]) -> None:
    # The Community Edition has neither the table nor its model.
    from core.foundation.db.models import MemoryAudit

    with db_engine.SessionLocal() as session:
        session.add_all([MemoryAudit(**row) for row in rows])
        session.commit()
