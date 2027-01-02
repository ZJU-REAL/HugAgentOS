"""Community project service and single-owner scope."""

from core.workspace.projects.base import BaseProjectService as ProjectService
from core.workspace.projects.personal_scope import (
    ProjectScope,
    build_project_ctx,
    build_project_ctx_from_chat_id,
    edition_project_context_keys,
    project_memory_policy,
    project_scope_from_chat_id,
    project_scope_from_context,
)
from fastapi import HTTPException


def transfer_project(*args, **kwargs):
    raise HTTPException(403, "团队项目仅商业版 EE 可用")
