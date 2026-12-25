"""Chat sessions and messages behind one service facade."""

from __future__ import annotations

from typing import Optional

from core.chat import (
    compaction_checkpoints,
    compaction_snapshots,
    compaction_types,
    message_queries,
    message_writes,
    session_operations,
)
from core.db.repository import AuditLogRepository, ChatMessageRepository, ChatSessionRepository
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
    delete_session = session_operations.delete_session
    search_sessions = session_operations.search_sessions

    # ── Message writes & queries ────────────────────────────────────────────
    add_message = message_writes.add_message
    upsert_message = message_writes.upsert_message
    delete_messages_from = message_writes.delete_messages_from
    update_message_extra_data = message_writes.update_message_extra_data
    list_all_messages = message_queries.list_all_messages
    list_messages = message_queries.list_messages
    get_message_by_id = message_queries.get_message_by_id
    get_message_by_index = message_queries.get_message_by_index
    get_user_message_before = message_queries.get_user_message_before

    # ── Compaction checkpoints & snapshots ──────────────────────────────────
    _invalidate_compaction_lineage_for_rewrite = (
        compaction_checkpoints.invalidate_compaction_lineage_for_rewrite
    )
    add_compaction_checkpoint = compaction_checkpoints.add_compaction_checkpoint
    _latest_compaction_checkpoint_fallback = (
        compaction_checkpoints.latest_compaction_checkpoint_fallback
    )
    _checkpoint_covered_seq = staticmethod(compaction_checkpoints.checkpoint_covered_seq)
    commit_compaction_checkpoint = compaction_checkpoints.commit_compaction_checkpoint
    has_pending_compaction_notice = compaction_checkpoints.has_pending_compaction_notice
    get_latest_compaction_checkpoint = compaction_checkpoints.get_latest_compaction_checkpoint
    _ensure_message_sequences = compaction_snapshots.ensure_message_sequences
    _ensure_compaction_state = compaction_snapshots.ensure_compaction_state
    acquire_compaction_snapshot = compaction_snapshots.acquire_compaction_snapshot
    release_compaction_lease = compaction_snapshots.release_compaction_lease

    def _acquire_compaction_snapshot(
        self,
        chat_id: str,
        *,
        owner: str,
        lease_seconds: int,
    ) -> Optional[compaction_types.CompactionSnapshot]:
        # Dynamic lookup so tests monkeypatching compaction_snapshots.acquire_compaction_snapshot_impl take effect.
        return compaction_snapshots.acquire_compaction_snapshot_impl(
            self, chat_id, owner=owner, lease_seconds=lease_seconds
        )
