"""Community database schema and personal resource ownership."""

from core.foundation.db.personal.model_fields import (
    EDITION_MODEL_EXPORTS,
    ArtifactEditionFields,
    ChatSessionEditionFields,
    MarketplaceListingEditionFields,
    ProjectEditionFields,
    UserAgentEditionFields,
    artifact_edition_table_args,
    chat_session_edition_table_args,
    project_edition_table_args,
    user_agent_edition_table_args,
)
from core.foundation.db.upgrades.personal_schema import (
    ce_create_all,
    ce_reconcile_schema,
    ce_reconcile_schema_midway,
)

EDITION_MODEL_NAMES = ()


def personal_artifact_scope_fields() -> dict[str, None]:
    return {}


def __getattr__(name):
    if name == "UserAgentRepository":
        from core.foundation.db.repository.personal_agent import UserAgentRepository

        return UserAgentRepository
    if name == "AuditLogRepository":
        from core.foundation.db.repository.personal_audit import AuditLogRepository

        return AuditLogRepository
    raise AttributeError(name)


def personal_index_scope(enterprise=False):
    return ""


def edition_model_exports():
    return {}
