"""Lark connection persistence metadata."""

from core.foundation.db.engine import Base
from integrations.cli_connection.models import DeviceFlowConnectionMixin, connection_table_args
from sqlalchemy import Column, String, Text


class LarkConnection(DeviceFlowConnectionMixin, Base):
    """Per-user Lark (Feishu) account connection (used by the feishu-cli plugin / lark-cli). 1:1 with users_shadow."""

    __tablename__ = "lark_connections"

    lark_open_id = Column(String(128))
    lark_name = Column(String(255))
    tenant_key = Column(String(128))
    login_device_code = Column(Text)

    __table_args__ = connection_table_args(
        "lark_connections", ("disconnected", "pending", "connected", "error")
    )
