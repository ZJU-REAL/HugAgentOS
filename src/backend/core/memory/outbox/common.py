"""Durable memory outbox: how a job stores whose memory it is about, and what it runs on."""

from __future__ import annotations

from typing import Any

from core.foundation.config.settings import settings
from core.foundation.db.engine import SessionLocal
from core.memory.context import MemoryContext

# The rest of the package reads these two from here.
__all__ = ["settings", "SessionLocal"]


class RetryableMemoryError(RuntimeError):
    pass


_CONTEXT_FIELDS = (
    "user_id",
    "workspace_id",
    "chat_id",
    "confidentiality",
    "actor",
    "write_enabled",
    "scope_user_id",
    "message_id",
    "effect_id",
)


def context_payload(ctx: MemoryContext) -> dict[str, Any]:
    return {name: getattr(ctx, name) for name in _CONTEXT_FIELDS}


def context_from_payload(payload: dict[str, Any]) -> MemoryContext:
    return MemoryContext(
        **{
            **{name: payload.get(name) for name in _CONTEXT_FIELDS},
            "user_id": str(payload.get("user_id") or ""),
            "workspace_id": str(payload.get("workspace_id") or "default"),
            "write_enabled": bool(payload.get("write_enabled")),
        }
    )
