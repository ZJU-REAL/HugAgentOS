"""Data access layer: every repository class, re-exported from its domain submodule."""

from core.foundation.db.edition import AuditLogRepository, UserAgentRepository
from core.foundation.db.repository.artifact import ArtifactRepository
from core.foundation.db.repository.catalog import CatalogRepository
from core.foundation.db.repository.chat import ChatMessageRepository, ChatSessionRepository
from core.foundation.db.repository.user import LocalUserRepository, UserRepository

__all__ = [
    "UserRepository",
    "LocalUserRepository",
    "ChatSessionRepository",
    "ChatMessageRepository",
    "CatalogRepository",
    "ArtifactRepository",
    "AuditLogRepository",
    "UserAgentRepository",
]
