"""SQLAlchemy ORM models — identity / teams."""
from core.foundation.db.utc_datetime import UTCDateTime
from core.foundation.infra.time import utc_now


from core.foundation.db.engine import Base
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import relationship
from core.foundation.db.models.column_types import JSONType


class UserShadow(Base):
    """User shadow table - synced from user center."""

    __tablename__ = "users_shadow"

    user_id = Column(String(64), primary_key=True)
    username = Column(String(255), nullable=False)
    email = Column(String(255))
    avatar_url = Column(Text)
    user_center_id = Column(String(64))
    extra_data = Column("metadata", JSONType, default={})  # Map to 'metadata' column in DB
    created_at = Column(UTCDateTime(timezone=True), default=utc_now)
    updated_at = Column(UTCDateTime(timezone=True), default=utc_now, onupdate=utc_now)
    last_sync_at = Column(UTCDateTime(timezone=True))

    chat_sessions = relationship("ChatSession", back_populates="user", cascade="all, delete-orphan")
    catalog_overrides = relationship(
        "CatalogOverride", back_populates="user", cascade="all, delete-orphan"
    )
    artifacts = relationship("Artifact", back_populates="user", cascade="all, delete-orphan")
    user_agents = relationship(
        "UserAgent", foreign_keys="[UserAgent.user_id]", back_populates="user"
    )

    __table_args__ = (
        Index("idx_users_shadow_user_center_id", "user_center_id"),
        Index("idx_users_shadow_updated_at", "updated_at"),
        Index("idx_users_shadow_username", "username"),
        # A local account signs in with its name, so no two local accounts share one. Local means
        # it is its own user center; names coming from SSO may repeat.
        Index(
            "uq_users_shadow_local_username",
            "username",
            unique=True,
            sqlite_where=text("user_center_id = user_id"),
            postgresql_where=text("user_center_id = user_id"),
        ),
        # 一个用户中心身份最多一行影子用户：否则"先查后建"在并发下会各建一行，而会话、生成物等
        # 都挂在 user_id 上，认到哪一行就只看得见那一行的数据（见 core.foundation.db.upgrades.identity_dedup）。
        # 局部索引：user_center_id 为空表示尚未绑定，彼此不冲突。
        Index(
            "uq_users_shadow_user_center_id",
            "user_center_id",
            unique=True,
            sqlite_where=text("user_center_id IS NOT NULL AND user_center_id <> ''"),
            postgresql_where=text("user_center_id IS NOT NULL AND user_center_id <> ''"),
        ),
        # 本地账号可以用邮箱登录，邮箱不能重复。只约束本地账号（自己就是自己的用户中心）：同一个人
        # 用同一邮箱登录两个云端时，桌面库里会有两行影子用户。
        Index(
            "uq_users_shadow_local_email",
            "email",
            unique=True,
            sqlite_where=text("user_center_id = user_id"),
            postgresql_where=text("user_center_id = user_id"),
        ),
    )


class LocalUser(Base):
    """Sensitive local-account info (password, status, contact details). 1:1 with users_shadow."""

    __tablename__ = "local_users"

    user_id = Column(
        String(64), ForeignKey("users_shadow.user_id", ondelete="CASCADE"), primary_key=True
    )
    password_hash = Column(String(255), nullable=False)
    nickname = Column(String(64))
    real_name = Column(String(64))
    phone = Column(String(32))
    status = Column(String(20), nullable=False, default="active")
    invited_by_code = Column(String(32))
    password_updated_at = Column(UTCDateTime(timezone=True))
    created_at = Column(UTCDateTime(timezone=True), default=utc_now)
    updated_at = Column(UTCDateTime(timezone=True), default=utc_now, onupdate=utc_now)

    __table_args__ = (
        CheckConstraint(
            "status IN ('active', 'disabled', 'pending')",
            name="local_users_status_check",
        ),
        Index("idx_local_users_status", "status"),
        Index("idx_local_users_phone", "phone"),
    )


class UserFolder(Base):
    """Personal folder in the My Space tree; NULL parent means the root directory.

    Depth and name rules are enforced by UserFolderService (core/workspace/files/spaces/folders.py).
    """

    __tablename__ = "user_folders"

    folder_id = Column(String(64), primary_key=True)
    user_id = Column(
        String(64),
        ForeignKey("users_shadow.user_id", ondelete="CASCADE"),
        nullable=False,
    )
    parent_folder_id = Column(
        String(64),
        ForeignKey("user_folders.folder_id", ondelete="CASCADE"),
        nullable=True,
    )
    name = Column(String(255), nullable=False)
    created_at = Column(UTCDateTime(timezone=True), default=utc_now)
    updated_at = Column(UTCDateTime(timezone=True), default=utc_now, onupdate=utc_now)
    deleted_at = Column(UTCDateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(
            "length(name) >= 1 AND length(name) <= 255",
            name="user_folders_name_length",
        ),
        CheckConstraint(
            "name NOT LIKE '%/%' AND name <> '.' AND name <> '..'",
            name="user_folders_name_safe",
        ),
        Index(
            "ux_user_folders_name", "user_id", "parent_folder_id", "name", unique=True,
            postgresql_where=text("deleted_at IS NULL"), sqlite_where=text("deleted_at IS NULL"),
        ),
        Index("idx_user_folders_user_parent", "user_id", "parent_folder_id"),
        Index("idx_user_folders_user_deleted", "user_id", "deleted_at"),
    )


class UserApiKey(Base):
    """Personal user API key: for invoking the agent over HTTP with the user's identity.

    ``key_hash`` (SHA256) serves the auth lookup of ``Authorization: Bearer sk-jx-...``,
    ``key_prefix`` the list display, and ``key_enc`` (Fernet) "copy again" through the reveal
    endpoint; the plaintext is otherwise returned only once, at creation.

    A non-null agent_id restricts the key to that agent's API sessions, project_id to a
    project's; both null is a full-account personal key.
    """

    __tablename__ = "user_api_keys"

    id = Column(String(64), primary_key=True)
    user_id = Column(
        String(64),
        ForeignKey("users_shadow.user_id", ondelete="CASCADE"),
        nullable=False,
    )
    # Immutable resource scope. No SET NULL FK: deleting an agent must never
    # promote its credential to an unrestricted personal key.
    agent_id = Column(String(64), nullable=True)
    project_id = Column(String(64), nullable=True)
    name = Column(String(128), nullable=False, default="API Key")
    key_prefix = Column(String(32), nullable=False)  # plaintext prefix, e.g. sk-jx-a1b2c3
    key_hash = Column(String(128), nullable=False)  # sha256(full key), unique
    key_enc = Column(Text)  # reversible ciphertext of the full key; NULL for legacy keys
    enabled = Column(Boolean, nullable=False, default=True)
    expires_at = Column(UTCDateTime(timezone=True))  # NULL = never expires
    last_used_at = Column(UTCDateTime(timezone=True))
    created_at = Column(UTCDateTime(timezone=True), default=utc_now)
    revoked_at = Column(UTCDateTime(timezone=True))  # Soft delete: revocation time

    __table_args__ = (
        UniqueConstraint("key_hash", name="uq_user_api_keys_key_hash"),
        Index("idx_user_api_keys_user_id", "user_id"),
        Index("idx_user_api_keys_user_agent", "user_id", "agent_id"),
        Index("idx_user_api_keys_user_project", "user_id", "project_id"),
        CheckConstraint("agent_id IS NULL OR project_id IS NULL", name="ck_user_api_keys_single_scope"),
        Index("idx_user_api_keys_key_hash", "key_hash"),
    )


# Optional modules own their dependent rows; all cleanups share this transaction.
from core.foundation.db.user_cleanup import install_user_cleanup

install_user_cleanup(UserShadow)
