"""Resumable sub-agent sessions for ``call_subagent``."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from typing import Any, Dict, List, Optional

from core.agent.constants import HUMAN_INTERACTION_STREAM_TTL_SECONDS
from core.foundation.infra.ephemeral import get_ephemeral_state

logger = logging.getLogger(__name__)
_KEY_PREFIX = "hugagent:subagent_session:"
_MAX_PAYLOAD_BYTES = 512 * 1024


def new_handle() -> str:
    return f"sub-{uuid.uuid4().hex[:10]}"


def _key(handle: str) -> str:
    return f"{_KEY_PREFIX}{handle}"


def _fit_payload(record: Dict[str, Any]) -> Optional[str]:
    """Serialize ``record``, dropping oldest intermediate turns until it fits."""
    messages: List[Dict[str, Any]] = list(record.get("messages") or [])
    payload = json.dumps(record, ensure_ascii=False)
    size = len(payload.encode("utf-8"))
    if size <= _MAX_PAYLOAD_BYTES:
        return payload
    if len(messages) <= 2:
        return None
    dropped = 0
    while size > _MAX_PAYLOAD_BYTES and len(messages) - dropped > 2:
        size -= len(json.dumps(messages[1 + dropped], ensure_ascii=False).encode("utf-8")) + 2
        dropped += 1
    del messages[1 : 1 + dropped]
    record["messages"] = messages
    return json.dumps(record, ensure_ascii=False) if size <= _MAX_PAYLOAD_BYTES else None


async def save(
    *, handle: str, agent_id: str, user_id: str, chat_id: Optional[str], messages: List[Dict[str, Any]],
) -> bool:
    if not handle or not messages:
        return False
    payload = await asyncio.to_thread(_fit_payload, {
        "agent_id": str(agent_id), "user_id": str(user_id or ""), "chat_id": str(chat_id or ""), "messages": messages,
    })
    if payload is None:
        logger.info("[subagent_sessions] context too large to persist: agent=%s", agent_id)
        return False
    try:
        await get_ephemeral_state().put(_key(handle), payload, ttl=HUMAN_INTERACTION_STREAM_TTL_SECONDS)
    except Exception as exc:  # noqa: BLE001
        logger.debug("[subagent_sessions] save failed, resume unavailable: %s", exc)
        return False
    return True


async def load(*, handle: str, agent_id: str, user_id: str) -> Optional[List[Dict[str, Any]]]:
    if not handle:
        return None
    try:
        raw = await get_ephemeral_state().get(_key(handle))
    except Exception as exc:  # noqa: BLE001
        logger.debug("[subagent_sessions] load failed: %s", exc)
        return None
    if raw is None:
        return None
    try:
        record = json.loads(raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw))
    except Exception:  # noqa: BLE001
        return None
    if record.get("agent_id") != str(agent_id) or record.get("user_id") != str(user_id or ""):
        return None
    messages = record.get("messages")
    return messages if isinstance(messages, list) and messages else None


__all__ = ["new_handle", "save", "load"]
