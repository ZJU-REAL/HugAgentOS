"""Which directory a chat's project confines the tools to, and what the agent is told about it.

Personal and local projects work the same in every edition and are handled here. The edition
modules (``personal_scope``, ``edition_ee.services.project_scope``) add what a team brings.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, NamedTuple, Optional, TypeVar

from core.foundation.db.models import ChatSession, UserFolder
from core.foundation.infra.failures import record_best_effort_failure
from core.workspace.projects.instructions import ProjectInstructionsService
from sqlalchemy.orm import Session


@dataclass(frozen=True)
class DirectoryScope:
    """``root_folder_id`` confines every /myspace path to that folder's subtree; ``folder_name``
    completes a bare ``/myspace/foo.txt`` into ``/myspace/<folder_name>/foo.txt``.
    """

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
        return self.kind == "team"


_Scope = TypeVar("_Scope", bound=DirectoryScope)


class LinkedFolder(NamedTuple):
    """The folder a project is bound to; all None for a project without one."""

    kind: Optional[str] = None
    folder_id: Optional[str] = None
    name: Optional[str] = None


def linked_folder(db: Session, kind: str, model: Any, folder_id: Optional[str]) -> LinkedFolder:
    if not folder_id:
        return LinkedFolder()
    row = db.query(model.name).filter(model.folder_id == folder_id).first()
    return LinkedFolder(kind, folder_id, row[0] if row else None)


def personal_folder(db: Session, project) -> LinkedFolder:
    folder_id = project.linked_folder_id if project.kind == "personal" else None
    return linked_folder(db, "personal", UserFolder, folder_id)


def local_scope(scope_type: type[_Scope], ctx: dict[str, Any]) -> _Scope:
    """The scope of a desktop local project: a real host folder, not a myspace folder."""
    slug, path = ctx.get("project_local_slug"), ctx.get("project_local_path")
    return scope_type(
        project_id=str(ctx["project_id"]),
        kind="local",
        root_folder_id="",
        folder_name=str(slug or ""),
        is_local=True,
        local_slug=str(slug) if slug else None,
        local_path=str(path) if path else None,
    )


def chat_project_id(db: Session, chat_id: Optional[str]) -> Optional[str]:
    """The project a live chat belongs to."""
    if not chat_id:
        return None
    return (
        db.query(ChatSession.project_id)
        .filter(ChatSession.chat_id == chat_id, ChatSession.deleted_at.is_(None))
        .scalar()
        or None
    )


def memory_enabled(project) -> bool:
    return bool((project.extra_data or {}).get("memory_enabled", True))


def _mount_local_folder(local: dict) -> None:
    """Preserve the host-directory mount; its contents are discovered through tools."""
    from core.workspace.sandbox.path_rules.local_projects import ensure_local_project_link

    path, slug = local.get("path"), local.get("slug")
    if path and slug:
        try:
            ensure_local_project_link(slug, path)
        except Exception as error:
            record_best_effort_failure("projects.personal_scope.local_mount", error)


def project_context(db: Session, project, folder: LinkedFolder) -> dict:
    """What a chat of this project carries: the keys the agent's prompt and tools read."""
    extra = project.extra_data or {}
    local = extra.get("local") or {}
    is_local = project.kind == "local"
    if is_local:
        _mount_local_folder(local)
    return {
        "project_id": project.project_id,
        "project_environment_config": extra.get("environment") or {"mode": "all"},
        "project_name": project.name,
        "project_instructions": ProjectInstructionsService(db).read(project)["instructions"],
        "project_folder_name": folder.name,
        "project_folder_kind": folder.kind,
        "project_folder_id": folder.folder_id,
        "project_kind": project.kind,
        "project_is_local": is_local,
        "project_local_path": local.get("path"),
        "project_local_slug": local.get("slug"),
        "memory_scope_user_id": None,
        "_memory_enabled": memory_enabled(project),
        "_memory_write_enabled": bool(extra.get("memory_write_enabled", True)),
    }
