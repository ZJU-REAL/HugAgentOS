"""Channel sessions responsibilities."""
from __future__ import annotations
import hashlib
from contextlib import contextmanager
from typing import Any, Dict, List, Optional
from integrations.channels.protocol import InboundMsg
from core.chat.context import resolve_enabled_capabilities
from core.foundation.db.json_merge import merge_json
from core.foundation.db.models import ChatSession
from integrations.channels.models import ChannelConnection, ChannelInboundReceipt
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from core.chat.service import ChatService
from integrations.channels import inbound_state
from integrations.channels.constants import RESET_COMMANDS, SEEN_MAX

def conv_key(msg: "InboundMsg") -> str:
    return f"{msg.channel_id}:{msg.external_conversation_id}"


def already_handled(message_id: str) -> bool:
    if not message_id:
        return False
    if message_id in inbound_state.seen_message_ids:
        return True
    inbound_state.seen_message_ids[message_id] = None
    if len(inbound_state.seen_message_ids) > SEEN_MAX:
        inbound_state.seen_message_ids.popitem(last=False)
    return False


def claim_message(db, channel_id: str, message_id: str) -> bool:
    """True for the one process that may answer this message; False when it was taken before."""
    receipt_id = hashlib.sha256(f"{channel_id}:{message_id}".encode()).hexdigest()
    db.add(ChannelInboundReceipt(receipt_id=receipt_id))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return False
    return True


def is_reset_command(text: Optional[str]) -> bool:
    return (text or "").strip().lower() in RESET_COMMANDS


def _active_sessions(db, channel_id: str, conversation_id: str):
    return (
        db.query(ChatSession)
        .filter(
            ChatSession.channel_id == channel_id,
            ChatSession.external_conversation_id == conversation_id,
            ChatSession.deleted_at.is_(None),
        )
        .order_by(ChatSession.created_at, ChatSession.chat_id)
    )


def active_session(db, channel_id: str, conversation_id: str) -> Optional[ChatSession]:
    """The conversation's current session; soft-deleted ones are excluded, which is how /new clears."""
    return _active_sessions(db, channel_id, conversation_id).first()


def reset_session(db, conn: ChannelConnection, msg: InboundMsg) -> None:
    """Soft-delete the current channel session; the next message creates a fresh empty one."""
    # Two processes could once create one each: clear all, or the leftover would come back.
    for existing in _active_sessions(db, conn.channel_id, msg.external_conversation_id).all():
        ChatService(db).delete_session_force(
            existing.chat_id, actor_user_id=conn.owner_user_id
        )


@contextmanager
def _creating(db, key: str):
    """One process at a time creates a conversation's session (its creation spans two commits)."""
    bind = db.get_bind()
    if bind.dialect.name != "postgresql":
        yield  # a single process: ``conv_locks`` already serializes the conversation
        return
    with bind.engine.begin() as connection:
        connection.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": key})
        yield


def find_or_create_session(
    db, conn: ChannelConnection, msg: InboundMsg
) -> ChatSession:
    """Reuse or create a session keyed by (channel_id, external_conversation_id), owned by the owner."""
    existing = active_session(db, conn.channel_id, msg.external_conversation_id)
    if existing is None:
        channel_id, conversation_id = conn.channel_id, msg.external_conversation_id
        with _creating(db, f"channel-session:{channel_id}:{conversation_id}"):
            existing = active_session(db, channel_id, conversation_id)
            if existing is None:
                return _create_session(db, conn, msg)
    # Backfill the p2p peer id: proactive delivery (automation etc.) needs it to locate
    # the recipient when sending back in a private chat; old sessions predate this field,
    # so we backfill on every inbound message.
    if msg.chat_type == "p2p" and msg.sender_id:
        if (existing.extra_data or {}).get("channel_peer_id") != msg.sender_id:
            update_metadata(db, existing, {"channel_peer_id": msg.sender_id})
    return existing


def update_metadata(db, session: ChatSession, patch: Dict[str, Any]) -> None:
    """Set these keys of the session's metadata; the web page writes other keys of the same row."""
    merge_json(db, ChatSession.extra_data, ChatSession.chat_id == session.chat_id, patch)
    db.commit()
    db.refresh(session)


def _create_session(db, conn: ChannelConnection, msg: InboundMsg) -> ChatSession:
    title = (msg.text or "渠道会话").strip()[:40] or "渠道会话"
    extra: Dict[str, Any] = {
        "source": f"channel:{conn.channel_type}",
        "channel_chat_type": msg.chat_type,
    }
    if msg.chat_type == "p2p" and msg.sender_id:
        extra["channel_peer_id"] = msg.sender_id
    session = ChatService(db).create_session(
        user_id=conn.owner_user_id,
        title=title,
        extra_data=extra,
    )
    session.channel_id = conn.channel_id
    session.external_conversation_id = msg.external_conversation_id
    db.commit()
    db.refresh(session)
    return session


def load_history(db, chat_id: str, owner_id: str) -> List[Dict[str, Any]]:
    """Load history as session_messages through the same loader as the web path.

    It keeps tool calls/results and reuses compaction checkpoints. Loading only plain
    user/assistant text would hide last turn's tool work from the model, which then redoes it.
    """
    from core.chat.compaction.service import load_session_history

    return load_session_history(ChatService(db), chat_id, owner_id) or []


def resolve_enabled(
    db, conn: ChannelConnection, owner_id: str
) -> Dict[str, Optional[List[str]]]:
    """Resolve the owner's capabilities, then narrow them by the resource_scope whitelist."""
    skills, agents, mcps = resolve_enabled_capabilities(db, owner_id)
    scope = conn.resource_scope if isinstance(conn.resource_scope, dict) else {}
    scoped_skills = scope.get("skill_ids")
    scoped_kbs = scope.get("kb_ids")
    return {
        # Whitelist present → narrow to it (the owner must still own these; catalog gating applies as usual)
        "enabled_skills": scoped_skills if isinstance(scoped_skills, list) else skills,
        "enabled_agents": agents,
        "enabled_mcps": mcps,
        "enabled_kbs": scoped_kbs if isinstance(scoped_kbs, list) else None,
    }
