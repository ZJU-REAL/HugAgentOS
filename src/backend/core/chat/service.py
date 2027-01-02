"""Chat sessions and messages behind one service facade."""

from __future__ import annotations

from core.chat.compaction import checkpoints as compaction_checkpoints
from core.chat.compaction import snapshots as compaction_snapshots
from core.chat.messages import queries as message_queries
from core.chat.messages import writes as message_writes
from core.chat.sessions import store as session_operations
from core.foundation.db.repository import (
    AuditLogRepository,
    ChatMessageRepository,
    ChatSessionRepository,
)
from sqlalchemy.orm import Session


class ChatService:
    """Service for chat-related operations."""

    def __init__(self, db: Session):
        self.db = db
        self.session_repo = ChatSessionRepository(db)
        self.message_repo = ChatMessageRepository(db)
        self.audit_repo = AuditLogRepository(db)

    # ── Session operations ──────────────────────────────────────────────────
    create_session = session_operations.create_session
    ensure_session = session_operations.ensure_session
    list_sessions = session_operations.list_sessions
    get_session = session_operations.get_session
    owned_session_ids = session_operations.owned_session_ids
    get_session_with_access = session_operations.get_session_with_access
    get_runtime_session_with_access = session_operations.get_runtime_session_with_access
    update_session_fields = session_operations.update_session_fields
    delete_session_force = session_operations.delete_session_force
    update_session = session_operations.update_session
    search_sessions = session_operations.search_sessions

    # ── Message writes & queries ────────────────────────────────────────────
    add_message = message_writes.add_message
    upsert_message = message_writes.upsert_message
    update_message_extra_data = message_writes.update_message_extra_data
    list_messages = message_queries.list_messages
    get_message_by_id = message_queries.get_message_by_id
    get_message_by_index = message_queries.get_message_by_index
    get_user_message_before = message_queries.get_user_message_before

    # ── Compaction checkpoints & snapshots ──────────────────────────────────
    invalidate_compaction_lineage_for_rewrite = (
        compaction_checkpoints.invalidate_compaction_lineage_for_rewrite
    )
    latest_compaction_checkpoint_fallback = (
        compaction_checkpoints.latest_compaction_checkpoint_fallback
    )
    checkpoint_covered_seq = staticmethod(compaction_checkpoints.checkpoint_covered_seq)
    commit_compaction_checkpoint = compaction_checkpoints.commit_compaction_checkpoint
    has_pending_compaction_notice = compaction_checkpoints.has_pending_compaction_notice
    get_latest_compaction_checkpoint = compaction_checkpoints.get_latest_compaction_checkpoint
    ensure_message_sequences = compaction_snapshots.ensure_message_sequences
    ensure_compaction_state = compaction_snapshots.ensure_compaction_state
    acquire_compaction_snapshot = compaction_snapshots.acquire_compaction_snapshot
    release_compaction_lease = compaction_snapshots.release_compaction_lease
