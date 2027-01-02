"""The stored L2 memories as a user manages them: list, rewrite and delete."""

from __future__ import annotations

import logging
from typing import Any, Callable, List, Optional, TypeVar

from core.foundation.infra.concurrency.background import run_effect
from core.memory.vector import client as backend
from core.memory.vector.expiry import memory_entry_expired

logger = logging.getLogger(__name__)

T = TypeVar("T")


def scope_filters(user_id: str, workspace_id: Optional[str]) -> dict:
    """mem0 filters for one subject's memories, in one workspace when it is given."""
    return {"user_id": user_id, **({"workspace_id": workspace_id} if workspace_id else {})}


def result_rows(result: Any) -> list:
    items = result.get("results", []) if isinstance(result, dict) else result
    return items if isinstance(items, list) else []


async def _call_store_or(default: T, op: Callable[[Any], T], *, fail_label: str) -> T:
    """:func:`backend.call_store`, answering ``default`` for a failure."""
    try:
        return await backend.call_store(op)
    except backend.StoreUnavailable:
        pass
    except Exception as exc:
        logger.warning("[MemoryService] %s失败: %s", fail_label, exc)
    return default


async def get_all_memories(
    user_id: str,
    workspace_id: Optional[str] = None,
    top_k: int = 200,
) -> List[dict]:
    """Get all non-expired memory entries for a user under a given workspace."""
    if not backend.settings.memory.enabled or not user_id:
        return []
    filters = scope_filters(user_id, workspace_id)
    return await _call_store_or(
        [],
        lambda mem: [
            i
            for i in result_rows(mem.get_all(filters=filters, top_k=top_k))
            if isinstance(i, dict) and not memory_entry_expired(i)
        ],
        fail_label="获取记忆列表",
    )


async def update_memory(memory_id: str, content: str) -> None:
    """Rewrite one memory's text in place, keeping its id and metadata; raises when it cannot."""

    def _rewrite(mem) -> None:
        current = mem.get(memory_id)
        if not current:
            raise ValueError("memory not found")
        mem.update(memory_id, content.strip(), metadata=dict(current.get("metadata") or {}))

    await backend.call_store(_rewrite, run=run_effect)


async def delete_memory(memory_id: str) -> bool:
    """Delete a single memory entry."""
    return await _call_store_or(
        False, lambda mem: (mem.delete(memory_id), True)[1], fail_label="单条删除"
    )


async def delete_all_memories(user_id: str) -> bool:
    """Clear all memories of a user."""
    if not backend.settings.memory.enabled or not user_id:
        return False
    return await _call_store_or(
        False, lambda mem: (mem.delete_all(user_id=user_id), True)[1], fail_label="批量删除"
    )
