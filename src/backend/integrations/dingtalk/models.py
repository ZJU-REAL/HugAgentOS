"""DingTalk connection metadata; secrets remain in per-user storage."""

from core.foundation.db.engine import Base
from integrations.cli_connection.models import DeviceFlowConnectionMixin, connection_table_args
from sqlalchemy import Column, String


class DingTalkConnection(DeviceFlowConnectionMixin, Base):
    """Per-user DingTalk account connection (used by the dingtalk skill / dws CLI). 1:1 with users_shadow."""

    __tablename__ = "dingtalk_connections"

    dingtalk_user_id = Column(String(128))
    dingtalk_name = Column(String(255))
    corp_id = Column(String(128))

    __table_args__ = connection_table_args(
        "dingtalk_connections", ("disconnected", "pending", "connected", "error")
    )
