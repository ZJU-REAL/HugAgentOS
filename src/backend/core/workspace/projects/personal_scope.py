"""Personal project scope for Community Edition."""

from __future__ import annotations

from typing import Any, Optional

from core.workspace.projects.access import live_project
from core.workspace.projects.scope import (
    DirectoryScope,
    chat_project_id,
    local_scope,
    memory_enabled,
    personal_folder,
    project_context,
)
from sqlalchemy.orm import Session

ProjectScope = DirectoryScope


def project_scope_from_context(ctx: dict[str, Any]) -> Optional[ProjectScope]:
    if not ctx.get("project_id"):
        return None
    if ctx.get("project_is_local"):
        return local_scope(ProjectScope, ctx)
    folder_id = ctx.get("project_folder_id")
    if ctx.get("project_folder_kind") != "personal" or not folder_id:
        return None
    return ProjectScope(
        project_id=str(ctx["project_id"]),
        kind="personal",
        root_folder_id=str(folder_id),
        folder_name=str(ctx.get("project_folder_name") or ""),
    )


def project_scope_from_chat_id(db: Session, chat_id: Optional[str]) -> Optional[ProjectScope]:
    project_id = chat_project_id(db, chat_id)
    project = live_project(db, project_id, "personal") if project_id else None
    if project is None or not project.linked_folder_id:
        return None
    folder = personal_folder(db, project)
    return ProjectScope(
        project_id=project.project_id,
        kind="personal",
        root_folder_id=folder.folder_id,
        folder_name=folder.name or "",
    )


def build_project_ctx(db: Session, project_id: Optional[str]) -> Optional[dict]:
    project = live_project(db, project_id, "personal", "local") if project_id else None
    return project_context(db, project, personal_folder(db, project)) if project else None


def build_project_ctx_from_chat_id(db: Session, chat_id: Optional[str]) -> Optional[dict]:
    return build_project_ctx(db, chat_project_id(db, chat_id))


def project_memory_policy(db: Session, project_id: str, user_id: str) -> Optional[tuple[bool, str]]:
    project = live_project(db, project_id, "personal")
    return (memory_enabled(project), user_id) if project is not None else None


def edition_project_context_keys() -> tuple[str, ...]:
    return ("project_environment_config", "project_environment_effective")


__all__ = [
    "ProjectScope",
    "build_project_ctx",
    "build_project_ctx_from_chat_id",
    "edition_project_context_keys",
    "project_memory_policy",
    "project_scope_from_chat_id",
    "project_scope_from_context",
]
