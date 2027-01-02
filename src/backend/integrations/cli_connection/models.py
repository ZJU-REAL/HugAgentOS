"""Shared SQLAlchemy mixins and table-arg helpers for per-user CLI connections."""

from __future__ import annotations

from typing import Sequence

from core.foundation.db.models.column_types import JSONType
from core.foundation.db.utc_datetime import UTCDateTime
from core.foundation.infra.time import utc_now
from sqlalchemy import CheckConstraint, Column, ForeignKey, Index, String, Text
from sqlalchemy.orm import declared_attr


class UserConnectionMixin:
    """Common 1:1 user-connection columns shared by dingtalk, lark, and email."""

    @declared_attr
    def user_id(cls):
        return Column(
            String(64),
            ForeignKey("users_shadow.user_id", ondelete="CASCADE"),
            primary_key=True,
        )

    status = Column(String(16), nullable=False, default="disconnected")
    last_verified_at = Column(UTCDateTime(timezone=True))
    last_error = Column(Text)
    created_at = Column(UTCDateTime(timezone=True), default=utc_now)
    updated_at = Column(UTCDateTime(timezone=True), default=utc_now, onupdate=utc_now)


class DeviceFlowConnectionMixin(UserConnectionMixin):
    """Additional columns shared by OAuth device-flow connections (dingtalk, lark)."""

    granted_scopes = Column(JSONType, default=list)
    login_verification_url = Column(Text)
    login_verification_url_complete = Column(Text)
    login_user_code = Column(String(64))
    login_started_at = Column(UTCDateTime(timezone=True))
    auth_bundle = Column(Text)


def connection_table_args(table_name: str, statuses: Sequence[str]) -> tuple:
    allowed = ", ".join(f"'{s}'" for s in statuses)
    return (
        CheckConstraint(f"status IN ({allowed})", name=f"{table_name}_status_check"),
        Index(f"idx_{table_name}_status", "status"),
    )
