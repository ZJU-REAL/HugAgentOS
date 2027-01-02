"""ORM models for message feedback, sandbox snapshots and tool media blobs."""
from __future__ import annotations
from core.foundation.db.utc_datetime import UTCDateTime
from core.foundation.infra.time import utc_now
from core.foundation.db.engine import Base
from sqlalchemy import BigInteger, CheckConstraint, Column, ForeignKey, LargeBinary, Index, Integer, String, Text
from core.foundation.db.models.column_types import BigIntPK, JSONType

class MessageFeedback(Base):
    """User evaluation of one assistant answer: verdict, reasons and an optional comment."""

    __tablename__ = "message_feedback"

    feedback_id = Column(BigIntPK, primary_key=True, autoincrement=True)
    message_id = Column(
        String(64),
        ForeignKey("chat_messages.message_id", ondelete="CASCADE"),
        nullable=False,
    )
    chat_id = Column(
        String(64),
        ForeignKey("chat_sessions.chat_id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id = Column(
        String(64),
        ForeignKey("users_shadow.user_id", ondelete="SET NULL"),
        nullable=True,
    )
    # Legacy like/dislike, still written (adopt → like, revise/reject → dislike) so older readers
    # and rolled-back releases keep working. The evaluation lives in ``verdict``.
    rating = Column(String(10), nullable=False)
    # 'adopt' | 'revise' | 'reject' (see core.chat.evaluation.feedback); NULL on rows written before it existed.
    verdict = Column(String(16), nullable=True)
    # Reason dimension keys picked for revise / reject, e.g. ["accuracy", "definition"].
    reasons = Column(JSONType, nullable=True)
    comment = Column(Text, nullable=True)
    created_at = Column(UTCDateTime(timezone=True), default=utc_now)
    updated_at = Column(UTCDateTime(timezone=True), default=utc_now, onupdate=utc_now)

    __table_args__ = (
        CheckConstraint(
            "rating IN ('like', 'dislike')", name="message_feedback_rating_check"
        ),
        Index("idx_message_feedback_message_id", "message_id"),
        Index("ux_message_feedback_message_user", "message_id", "user_id", unique=True),
        Index("idx_message_feedback_chat_id", "chat_id"),
        Index("idx_message_feedback_user_id", "user_id"),
        Index("idx_message_feedback_updated_at", "updated_at"),
    )


class ChatSandboxSnapshot(Base):
    """Per-chat opensandbox snapshot pointer: at most one row (the latest) per chat.

    The idle worker upserts it on snapshot+kill; the chat's next
    _get_or_create_session restores the filesystem from it. The GC worker deletes
    expired rows together with the remote snapshot. Design in
    internal design docs.
    """

    __tablename__ = "chat_sandbox_snapshots"

    chat_id = Column(String(64), primary_key=True)
    snapshot_id = Column(String(64), nullable=False, unique=True)
    sandbox_id = Column(String(64), nullable=False)  # source sandbox, for debugging / reconciliation
    created_at = Column(UTCDateTime(timezone=True), nullable=False, default=utc_now)
    expires_at = Column(UTCDateTime(timezone=True), nullable=False)  # created_at + retention days
    size_bytes = Column(BigInteger)  # for metrics, nullable
    extra = Column("metadata", JSONType, default=dict)  # reserved: image uri / pool kind / notes

    __table_args__ = (
        Index("idx_chat_sandbox_snapshots_expires", "expires_at"),
        Index("idx_chat_sandbox_snapshots_created", "created_at"),
    )


class ChatSandboxSnapshotJob(Base):
    """An idle chat's snapshot attempt that the controller is creating or that failed.

    A controller snapshot is an asynchronous job that outlives any backend request
    and any maintenance leader. This row is its handle: the outcome is read from the
    controller, never decided by a local timer. It is removed once the snapshot
    becomes the restore point in ``chat_sandbox_snapshots`` or is discarded.

    ``state``: ``creating`` (the controller is working on ``snapshot_id``) or
    ``failed`` (backing off until ``retry_after``). Snapshots to delete go to
    ``sandbox_snapshot_deletions`` instead, so a delete the controller keeps
    refusing never blocks the next attempt.
    """

    __tablename__ = "chat_sandbox_snapshot_jobs"

    chat_id = Column(String(64), primary_key=True)
    sandbox_id = Column(String(64), nullable=False)
    snapshot_id = Column(String(64))
    state = Column(String(16), nullable=False)
    # Taken before the create request: any use of the chat after this instant
    # means the snapshot may not hold the workspace the chat now has.
    started_at = Column(UTCDateTime(timezone=True), nullable=False)
    failures = Column(Integer, nullable=False, default=0)
    retry_after = Column(UTCDateTime(timezone=True))
    last_error = Column(String(500))

    __table_args__ = (
        CheckConstraint(
            "state IN ('creating', 'failed')",
            name="chat_sandbox_snapshot_jobs_state_check",
        ),
        Index("idx_chat_sandbox_snapshot_jobs_state", "state"),
    )


class SandboxSnapshotDeletion(Base):
    """A controller snapshot nothing references any more, waiting to be deleted.

    Failed and discarded attempts and replaced restore points are queued here in
    the same transaction that drops their last reference, so none is forgotten
    between the decision and the remote delete. Rows are retried until the
    controller confirms the deletion (404 counts).
    """

    __tablename__ = "sandbox_snapshot_deletions"

    snapshot_id = Column(String(64), primary_key=True)
    chat_id = Column(String(64))
    reason = Column(String(200))
    queued_at = Column(UTCDateTime(timezone=True), nullable=False, default=utc_now)
    attempts = Column(Integer, nullable=False, default=0)
    last_error = Column(String(500))


class ToolMediaBlob(Base):
    """工具返回的媒体字节，按内容寻址，供历史回放取回原件。

    ``model_steps`` 回放应当得到模型当时真正看过的那串消息；若把图换成一句占位文字，模型
    下一轮就看不见图，却会拿剩下的信息接着编。

    字节单独放一张表、``model_steps`` 里只留 ``sha256`` 指针：每一轮拼上下文都要整列读出
    ``model_steps``，内联一两兆的图会让每轮都重读一遍。主键是内容哈希，同一张图只存一份。

    与历史行同库，备份、迁移、恢复不会走散。字节先写、引用后写，中途崩溃最坏留下一份没人
    引用的字节，不会出现「引用还在、字节没了」。
    """

    __tablename__ = "tool_media_blobs"

    sha256 = Column(String(64), primary_key=True)
    media_type = Column(String(128), nullable=False)
    data = Column(LargeBinary, nullable=False)
    size_bytes = Column(Integer, nullable=False)
    created_at = Column(UTCDateTime(timezone=True), nullable=False, default=utc_now)

    __table_args__ = (Index("idx_tool_media_blobs_created", "created_at"),)
