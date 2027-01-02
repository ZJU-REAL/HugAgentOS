"""Email connection persistence metadata."""

from core.foundation.db.engine import Base
from integrations.cli_connection.models import UserConnectionMixin, connection_table_args
from sqlalchemy import Column, Integer, String, Text


class EmailConnection(UserConnectionMixin, Base):
    """Per-user email account connection (used by the email plugin / himalaya CLI). 1:1 with users_shadow."""

    __tablename__ = "email_connections"

    email_address = Column(String(320))
    display_name = Column(String(255))
    provider = Column(String(32))

    imap_host = Column(String(255))
    imap_port = Column(Integer)
    imap_security = Column(String(16))
    smtp_host = Column(String(255))
    smtp_port = Column(Integer)
    smtp_security = Column(String(16))

    secret_enc = Column(Text)
    config_bundle = Column(Text)

    __table_args__ = connection_table_args(
        "email_connections", ("disconnected", "connected", "error")
    )
