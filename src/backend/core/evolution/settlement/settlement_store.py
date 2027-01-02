"""Persist the turn's evolution summary onto ``chat_messages.metadata``."""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, Optional

from core.evolution.constants import METADATA_KEY
from core.evolution.settlement.settlement import EvolutionSummary
from core.foundation.db.engine import SessionLocal
from core.foundation.db.json_merge import merge_json
from core.foundation.db.models import ChatMessage

logger = logging.getLogger(__name__)


def _mutate_message_summary(
    message_id: str,
    mutate: Callable[[Dict[str, Any]], Optional[Dict[str, Any]]],
    op_name: str,
) -> bool:
    if not message_id:
        return False
    try:
        with SessionLocal() as db:
            # Two edits of the card take turns; other keys of the document are never written.
            stored = (
                db.query(ChatMessage.extra_data)
                .filter(ChatMessage.message_id == message_id)
                .with_for_update()
                .first()
            )
            if stored is None:
                return False
            updated = mutate(dict((stored[0] or {}).get(METADATA_KEY) or {}))
            if updated is None:
                return False
            merge_json(
                db,
                ChatMessage.extra_data,
                ChatMessage.message_id == message_id,
                {METADATA_KEY: updated},
            )
            db.commit()
            return True
    except Exception as exc:
        logger.warning("[evolution] %s failed for %s: %s", op_name, message_id, exc)
        return False


def readable_message_id(message_id: Optional[str], user_id: str) -> Optional[str]:
    """``message_id`` if this user can open the conversation it belongs to, else ``None``.

    The card quotes the memories a turn wrote, so it is as private as the conversation.
    """
    if not message_id:
        return None
    from core.chat.service import ChatService

    with SessionLocal() as db:
        chat_id = (
            db.query(ChatMessage.chat_id).filter(ChatMessage.message_id == message_id).scalar()
        )
        if (
            chat_id is None
            or ChatService(db).get_runtime_session_with_access(chat_id, user_id) is None
        ):
            return None
    return message_id


def persist_summary(message_id: str, summary: EvolutionSummary) -> bool:
    """Write the summary onto the assistant message. Never raises."""
    if summary is None:
        return False
    return _mutate_message_summary(message_id, lambda _: summary.to_dict(), "persisting summary")


def load_summary(message_id: str) -> Optional[Dict[str, Any]]:
    """Read back a persisted summary, for the settlement-query endpoint."""
    if not message_id:
        return None
    try:
        with SessionLocal() as db:
            extra = (
                db.query(ChatMessage.extra_data)
                .filter(ChatMessage.message_id == message_id)
                .scalar()
            )
            return (extra or {}).get(METADATA_KEY)
    except Exception as exc:
        logger.warning("[evolution] loading summary failed for %s: %s", message_id, exc)
        return None


def drop_entry(message_id: str, handle: str) -> bool:
    """Remove one memory from a persisted card, after the user deleted it."""
    if not handle:
        return False

    def _drop(summary: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        orig = summary.get("entries") or []
        entries = [e for e in orig if e.get("handle") != handle]
        if len(entries) == len(orig):
            return None
        summary["entries"] = entries
        summary["gain"] = len(entries)
        if not entries:
            summary["state"] = "empty"
        return summary

    return _mutate_message_summary(message_id, _drop, "dropping entry")


def update_entry_text(message_id: str, handle: str, text: str) -> bool:
    """Rewrite one memory's text on a persisted card, after the user edited it."""
    if not handle or not text:
        return False

    def _update(summary: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        entries = [dict(e) for e in (summary.get("entries") or [])]
        edited = [e for e in entries if e.get("handle") == handle]
        if not edited:
            return None
        for item in edited:
            item.update(text=text, action="edited")
        summary["entries"] = entries
        return summary

    return _mutate_message_summary(message_id, _update, "updating entry")
