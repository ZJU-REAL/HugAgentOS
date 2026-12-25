"""Personal project scope for Community Edition."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


@dataclass(frozen=True)
class ProjectScope:
    project_id: str
    kind: str
    root_folder_id: str
    folder_name: str
    # Desktop local mode: the project points at a real host folder (``local_path``), surfaced
    # in the sandbox under ``local/<local_slug>``.
    is_local: bool = False
    local_slug: Optional[str] = None
    local_path: Optional[str] = None

    @property
    def is_personal(self) -> bool:
        return self.kind == "personal"

    @property
    def is_team(self) -> bool:
        return False


def _live_chat(db: "Session", chat_id: str):
    from core.db.models import ChatSession

    return (
        db.query(ChatSession)
        .filter(ChatSession.chat_id == chat_id, ChatSession.deleted_at.is_(None))
        .first()
    )


def _live_project(db: "Session", project_id: str, *kinds: str):
    from core.db.models import Project

    return (
        db.query(Project)
        .filter(
            Project.project_id == project_id,
            Project.kind.in_(kinds),
            Project.deleted_at.is_(None),
        )
        .first()
    )


def _folder_name(db: "Session", folder_id: str) -> Optional[str]:
    from core.db.models import UserFolder

    row = db.query(UserFolder.name).filter(UserFolder.folder_id == folder_id).first()
    return row[0] if row else None


def project_scope_from_context(ctx: dict[str, Any]) -> Optional[ProjectScope]:
    if not ctx.get("project_id"):
        return None
    # Desktop local project: scoped to a real host folder, not a myspace folder.
    if ctx.get("project_is_local"):
        slug = ctx.get("project_local_slug")
        return ProjectScope(
            project_id=str(ctx["project_id"]),
            kind="local",
            root_folder_id="",
            folder_name=str(slug or ""),
            is_local=True,
            local_slug=(str(slug) if slug else None),
            local_path=(str(ctx["project_local_path"]) if ctx.get("project_local_path") else None),
        )
    if ctx.get("project_folder_kind") != "personal":
        return None
    folder_id = ctx.get("project_folder_id")
    if not folder_id:
        return None
    return ProjectScope(
        project_id=str(ctx["project_id"]),
        kind="personal",
        root_folder_id=str(folder_id),
        folder_name=str(ctx.get("project_folder_name") or ""),
    )


def project_scope_from_chat_id(db: "Session", chat_id: Optional[str]) -> Optional[ProjectScope]:
    if not chat_id:
        return None
    chat = _live_chat(db, chat_id)
    if chat is None or not chat.project_id:
        return None
    project = _live_project(db, chat.project_id, "personal")
    if project is None or not project.linked_folder_id:
        return None
    return ProjectScope(
        project_id=project.project_id,
        kind="personal",
        root_folder_id=project.linked_folder_id,
        folder_name=_folder_name(db, project.linked_folder_id) or "",
    )


def build_project_ctx(db: "Session", project_id: Optional[str]) -> Optional[dict]:
    if not project_id:
        return None
    from core.projects.instructions import ProjectInstructionsService

    project = _live_project(db, project_id, "personal", "local")
    if project is None:
        return None
    project_kind = getattr(project, "kind", "personal")
    is_local = project_kind == "local"
    local = (project.extra_data or {}).get("local") or {}
    folder_name = _folder_name(db, project.linked_folder_id) if project.linked_folder_id else None
    if is_local:
        # Preserve the host-directory mount; discover its contents through tools.
        from core.sandbox.workspace.mounts import ensure_local_project_link

        path, slug = local.get("path"), local.get("slug")
        if path and slug:
            try:
                ensure_local_project_link(slug, path)
            except Exception as error:
                from core.infra.failures import record_best_effort_failure

                record_best_effort_failure("projects.personal_scope.local_mount", error)
    return {
        "project_id": project_id,
        "project_environment_config": (project.extra_data or {}).get("environment")
        or {"mode": "all"},
        "project_name": project.name,
        "project_instructions": ProjectInstructionsService(db).read(project)["instructions"],
        "project_folder_name": folder_name,
        "project_folder_kind": "personal" if project.linked_folder_id else None,
        "project_folder_id": project.linked_folder_id,
        "project_kind": project_kind,
        "project_is_local": is_local,
        "project_local_path": local.get("path"),
        "project_local_slug": local.get("slug"),
        "memory_scope_user_id": None,
        "_memory_enabled": bool((project.extra_data or {}).get("memory_enabled", True)),
        "_memory_write_enabled": bool((project.extra_data or {}).get("memory_write_enabled", True)),
    }


def build_project_ctx_from_chat_id(db: "Session", chat_id: Optional[str]) -> Optional[dict]:
    if not chat_id:
        return None
    chat = _live_chat(db, chat_id)
    return build_project_ctx(db, chat.project_id) if chat and chat.project_id else None


def project_memory_policy(
    db: "Session", project_id: str, user_id: str
) -> Optional[tuple[bool, str]]:
    project = _live_project(db, project_id, "personal")
    if project is None:
        return None
    return bool((project.extra_data or {}).get("memory_enabled", True)), user_id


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
