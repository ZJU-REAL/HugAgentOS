"""Projects of one user: personal ones in My Space and local ones on the user's machine.

The whole service in Community Edition; ``edition_ee.services.project_service`` adds teams.
"""

from __future__ import annotations

import uuid
from typing import Any, Dict, Iterable, List, Optional, Tuple

from core.foundation.auth.edition import ProjectAccessInfo, ProjectPermissionLevel, resolve_project_permission
from core.foundation.db.personal.file_names import personal_artifact_predicates
from core.foundation.db.models import Artifact, ChatSession, Project, ProjectFavorite, UserFolder, UserShadow
from core.foundation.db.reserved_chats import ordinary_chat_filter
from core.workspace.files.spaces.folders import UserFolderService
from core.foundation.infra.time import utc_now
from core.workspace.projects.access import live_project
from core.workspace.projects.constants import ADMIN_FIELDS, EDIT_FIELDS, MAX_PROJECT_NAME
from core.workspace.projects.instructions import ProjectInstructionsService
from core.workspace.projects.project_names import (
    clean_project_name,
    next_available_folder_name,
    slugify,
)
from core.workspace.projects.summary import summarize
from fastapi import HTTPException
from sqlalchemy import and_, desc, func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

_MEMORY_SWITCHES = ("memory_enabled", "memory_write_enabled")
_MAX_SUBTREE = 5000

FolderChildren = Dict[str, List[str]]  # parent folder id → child folder ids


def new_project_id() -> str:
    return f"prj_{uuid.uuid4().hex[:16]}"


def live_chats():
    """SQL clause for ordinary chats that were not deleted."""
    return and_(ChatSession.deleted_at.is_(None), ordinary_chat_filter(ChatSession.chat_id))


def _own_chats(user_id: str):
    return and_(ChatSession.user_id == user_id, live_chats())


def folder_children(db: Session, model: Any, *owner: Any) -> FolderChildren:
    """The live folders ``owner`` (conditions on ``model``) selects, from one query."""
    children: FolderChildren = {}
    for folder_id, parent_id in db.query(model.folder_id, model.parent_folder_id).filter(
        *owner, model.parent_folder_id.isnot(None), model.deleted_at.is_(None)
    ):
        children.setdefault(parent_id, []).append(folder_id)
    return children


def folder_subtree(root_id: str, children: FolderChildren) -> List[str]:
    """The folder and everything below it."""
    found: Dict[str, None] = {}
    stack = [root_id]
    while stack and len(found) < _MAX_SUBTREE:
        folder_id = stack.pop()
        if folder_id not in found:
            found[folder_id] = None
            stack.extend(children.get(folder_id, ()))
    return list(found)


def names_by_id(db: Session, key: Any, name: Any, ids: Iterable[Optional[str]]) -> Dict[str, str]:
    """``{id: name}`` of the rows with these ids; None entries are ignored."""
    wanted = {ident for ident in ids if ident}
    return dict(db.query(key, name).filter(key.in_(wanted)).all()) if wanted else {}


def chat_item(row: ChatSession, *, owner_name: Optional[str], is_owner: bool, marks: Any) -> dict:
    """One chat of a project's chat list; ``marks`` holds the viewer's pin and star."""
    return {
        "chat_id": row.chat_id,
        "title": row.title,
        "pinned": bool(marks and marks.pinned),
        "favorite": bool(marks and marks.favorite),
        "message_count": int(row.message_count or 0),
        "last_message_at": row.last_message_at.isoformat() if row.last_message_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "project_id": row.project_id,
        "owner_user_id": row.user_id,
        "owner_name": owner_name,
        "is_owner": is_owner,
    }


def apply_settings(project: Project, patch: Dict[str, Any]) -> None:
    """The settings of a patch that need no further check."""
    if "description" in patch:
        project.description = (patch["description"] or "").strip() or None
    if "pinned" in patch:
        project.pinned = bool(patch["pinned"])
    if "icon_color" in patch:
        project.icon_color = (patch["icon_color"] or "").strip() or None
    switches = {key: bool(patch[key]) for key in _MEMORY_SWITCHES if key in patch}
    if switches:
        # Reads default to True when absent. A new dict, or SQLAlchemy would not see the change.
        project.extra_data = {**(project.extra_data or {}), **switches}


class BaseProjectService:
    def __init__(self, db: Session):
        self.db = db

    def _page(
        self, visible: Any, *, q: Optional[str], sort: str, page: int, page_size: int
    ) -> Tuple[List[Project], int]:
        """One page of the live projects ``visible`` selects, and how many there are."""
        query = self.db.query(Project).filter(Project.deleted_at.is_(None), visible)
        if q:
            pattern = f"%{q.strip()}%"
            query = query.filter(
                or_(Project.name.ilike(pattern), Project.description.ilike(pattern))
            )
        total = query.count()
        if sort == "name":
            query = query.order_by(Project.name.asc())
        elif sort == "created":
            query = query.order_by(desc(Project.created_at))
        else:
            query = query.order_by(desc(Project.pinned), desc(Project.last_activity_at))
        return query.offset((page - 1) * page_size).limit(page_size).all(), total

    def _favorite_ids(self, user_id: str, projects: List[Project]) -> set[str]:
        if not projects:
            return set()
        rows = self.db.query(ProjectFavorite.project_id).filter(
            ProjectFavorite.user_id == user_id,
            ProjectFavorite.project_id.in_([project.project_id for project in projects]),
        )
        return {project_id for (project_id,) in rows}

    def _chat_counts(self, projects: List[Project], counted: Any) -> Dict[str, int]:
        """How many chats ``counted`` selects in each project."""
        if not projects:
            return {}
        return dict(
            self.db.query(ChatSession.project_id, func.count(ChatSession.chat_id))
            .filter(
                ChatSession.project_id.in_([project.project_id for project in projects]), counted
            )
            .group_by(ChatSession.project_id)
            .all()
        )

    def _personal_file_counts(self, user_id: str, projects: List[Project]) -> Dict[str, int]:
        """Live files per project of the listed personal ones, which all belong to ``user_id``.

        One map of folders and one of counts serve the whole page.
        """
        roots = {
            project.project_id: project.linked_folder_id
            for project in projects
            if project.kind == "personal" and project.linked_folder_id
        }
        if not roots:
            return {}
        children = folder_children(self.db, UserFolder, UserFolder.user_id == user_id)
        per_folder = dict(
            self.db.query(Artifact.user_folder_id, func.count(Artifact.artifact_id))
            .filter(
                Artifact.user_id == user_id,
                *personal_artifact_predicates(Artifact),
                Artifact.user_folder_id.isnot(None),
                Artifact.deleted_at.is_(None),
            )
            .group_by(Artifact.user_folder_id)
            .all()
        )
        return {
            project_id: sum(per_folder.get(folder, 0) for folder in folder_subtree(root, children))
            for project_id, root in roots.items()
        }

    def _file_count(self, project: Project) -> int:
        counts = self._personal_file_counts(project.owner_user_id, [project])
        return counts.get(project.project_id, 0)

    def list_visible(
        self,
        user_id: str,
        *,
        q: Optional[str] = None,
        sort: str = "-last_activity_at",
        page: int = 1,
        page_size: int = 30,
    ) -> Tuple[List[Dict[str, Any]], int]:
        own = and_(Project.kind.in_(["personal", "local"]), Project.owner_user_id == user_id)
        projects, total = self._page(own, q=q, sort=sort, page=page, page_size=page_size)
        favorites = self._favorite_ids(user_id, projects)
        chats = self._chat_counts(projects, _own_chats(user_id))
        files = self._personal_file_counts(user_id, projects)
        folders = names_by_id(
            self.db,
            UserFolder.folder_id,
            UserFolder.name,
            [project.linked_folder_id for project in projects],
        )
        return [
            summarize(
                project,
                favorite=project.project_id in favorites,
                folder_name=folders.get(project.linked_folder_id),
                file_count=files.get(project.project_id, 0),
                chat_count=chats.get(project.project_id, 0),
            )
            for project in projects
        ], total

    def _name_taken(self, kind: str, owner: str, name: str, *, exclude_id: Optional[str] = None) -> bool:
        query = self.db.query(Project.project_id).filter(
            Project.kind == kind,
            Project.owner_user_id == owner,
            Project.name == name,
            Project.deleted_at.is_(None),
        )
        if exclude_id is not None:
            query = query.filter(Project.project_id != exclude_id)
        return query.first() is not None

    def _insert_project(self, user_id: str, name: str, description: Optional[str], **fields) -> Project:
        now = utc_now()
        project = Project(
            name=name,
            description=(description or "").strip() or None,
            owner_user_id=user_id,
            pinned=False,
            created_at=now,
            updated_at=now,
            last_activity_at=now,
            **fields,
        )
        self.db.add(project)
        self._commit_unique()
        self.db.refresh(project)
        return project

    def _commit_unique(self) -> None:
        """Commit; a name or folder another request took meanwhile gets the usual message."""
        try:
            self.db.commit()
        except IntegrityError as exc:
            self.db.rollback()
            taken = "该文件夹已被其它项目挂钩" if "linked" in str(exc.orig) else "同名项目已存在"
            raise HTTPException(status_code=400, detail=taken) from exc

    def create_personal(
        self,
        user_id: str,
        name: str,
        description: Optional[str] = None,
        *,
        linked_folder_id: Optional[str] = None,
    ) -> Project:
        clean = clean_project_name(name)
        if self._name_taken("personal", user_id, clean):
            raise HTTPException(status_code=400, detail="同名项目已存在")

        if linked_folder_id:
            folder = (
                self.db.query(UserFolder)
                .filter(
                    UserFolder.folder_id == linked_folder_id,
                    UserFolder.user_id == user_id,
                    UserFolder.deleted_at.is_(None),
                )
                .first()
            )
            if folder is None:
                raise HTTPException(status_code=400, detail="目标文件夹不存在")
            if (
                self.db.query(Project.project_id)
                .filter(
                    Project.linked_folder_id == linked_folder_id,
                    Project.deleted_at.is_(None),
                )
                .first()
            ):
                raise HTTPException(status_code=400, detail="该文件夹已被其它项目挂钩")
        else:
            folder_name = next_available_folder_name(
                clean,
                self.db.query(UserFolder.name)
                .filter(
                    UserFolder.user_id == user_id,
                    UserFolder.parent_folder_id.is_(None),
                    UserFolder.deleted_at.is_(None),
                )
                .all(),
            )
            result = UserFolderService(self.db).create_folder(
                user_id=user_id, parent_folder_id=None, name=folder_name, actor=user_id
            )
            if not result.ok or not result.folder_id:
                raise HTTPException(status_code=400, detail=result.message or "新建项目文件夹失败")
            linked_folder_id = result.folder_id
        return self._insert_project(
            user_id, clean, description, kind="personal", project_id=new_project_id(),
            linked_folder_id=linked_folder_id, extra_data={},
        )

    def get_raw(self, project_id: str) -> Optional[Project]:
        """The live project, without authorization."""
        return live_project(self.db, project_id, "personal", "local")

    def create_local(
        self,
        user_id: str,
        name: str,
        local_path: str,
        *,
        description: Optional[str] = None,
        machine: Optional[str] = None,
    ) -> Project:
        """Create a desktop **local** project bound to a real host folder.

        Host path, machine and workspace slug live in ``extra_data['local']``. The folder is
        never created or deleted here: the desktop shell authorizes it and it already exists.
        """
        clean = clean_project_name(name)
        path = (local_path or "").strip()
        if not path:
            raise HTTPException(status_code=400, detail="本地项目必须指定文件夹路径")
        if self._name_taken("local", user_id, clean):
            raise HTTPException(status_code=400, detail="同名本地项目已存在")

        project_id = new_project_id()
        # Stable, filesystem-safe and unique per project: the sandbox ``local/<slug>`` mount name.
        slug = f"{slugify(clean)}-{project_id[-6:]}"
        return self._insert_project(
            user_id, clean, description, kind="local", project_id=project_id,
            linked_folder_id=None,
            extra_data={"local": {"path": path, "slug": slug, "machine": machine}},
        )

    def get(
        self, project_id: str, user_id: str, *, access: Optional[ProjectAccessInfo] = None
    ) -> Optional[Dict[str, Any]]:
        # The shared project operation supplies access from the route. Personal-project
        # permissions are still checked against the current project row.
        project = self.get_raw(project_id)
        if project is None or resolve_project_permission(self.db, user_id, project) == "none":
            return None
        folder_id = project.linked_folder_id
        folders = names_by_id(self.db, UserFolder.folder_id, UserFolder.name, [folder_id])
        data = summarize(
            project,
            favorite=self._favorite(project_id, user_id) is not None,
            folder_name=folders.get(folder_id),
            file_count=self._file_count(project),
            chat_count=self._chat_counts([project], _own_chats(user_id)).get(project_id, 0),
        )
        data.update(ProjectInstructionsService(self.db).read(project))
        return data

    def update(
        self,
        project_id: str,
        user_id: str,
        patch: Dict[str, Any],
        *,
        level: ProjectPermissionLevel,
        is_owner: bool = False,
    ) -> Optional[Dict[str, Any]]:
        patch = dict(patch)
        expected_revision = patch.pop("instructions_revision", None)
        project = self.get_raw(project_id)
        if project is None:
            return None
        for key in patch:
            if key in ADMIN_FIELDS and level != "admin":
                raise HTTPException(status_code=403, detail=f"仅项目管理员可修改 {key}")
            if key not in ADMIN_FIELDS | EDIT_FIELDS:
                raise HTTPException(status_code=400, detail=f"不支持修改字段: {key}")
        if "name" in patch:
            clean = (patch["name"] or "").strip()
            if not clean or len(clean) > MAX_PROJECT_NAME:
                raise HTTPException(status_code=400, detail="项目名不合法")
            if self._name_taken("personal", project.owner_user_id, clean, exclude_id=project_id):
                raise HTTPException(status_code=400, detail="同名项目已存在")
            project.name = clean
        apply_settings(project, patch)
        if "instructions" in patch:
            ProjectInstructionsService(self.db).write(
                project, user_id, patch["instructions"] or "",
                expected_revision=expected_revision,
            )

        project.updated_at = utc_now()
        self._commit_unique()
        return self.get(project_id, user_id)

    def soft_delete(self, project_id: str, user_id: str) -> bool:
        project = self.get_raw(project_id)
        if project is None:
            return False
        project.deleted_at = utc_now()
        self.db.commit()
        return True

    def _favorite(self, project_id: str, user_id: str) -> Optional[ProjectFavorite]:
        return self.db.query(ProjectFavorite).filter(
            ProjectFavorite.project_id == project_id, ProjectFavorite.user_id == user_id
        ).first()

    def toggle_favorite(self, project_id: str, user_id: str, on: bool) -> bool:
        row = self._favorite(project_id, user_id)
        if on and row is None:
            self.db.add(ProjectFavorite(project_id=project_id, user_id=user_id))
        elif not on and row is not None:
            self.db.delete(row)
        self.db.commit()
        return on

    def touch_activity(self, project_id: str) -> None:
        project = self.get_raw(project_id)
        if project is not None:
            project.last_activity_at = utc_now()
            self.db.commit()

    def list_chats(
        self,
        project_id: str,
        user_id: str,
        page: int = 1,
        page_size: int = 30,
        scope: str = "all",
    ) -> Tuple[List[Dict[str, Any]], int]:
        query = self.db.query(ChatSession).filter(
            ChatSession.project_id == project_id,
            _own_chats(user_id),
        )
        total = query.count()
        rows = (
            query.order_by(desc(ChatSession.updated_at))
            .offset((page - 1) * page_size)
            .limit(page_size)
            .all()
        )
        names = names_by_id(self.db, UserShadow.user_id, UserShadow.username, [user_id])
        return [
            chat_item(row, owner_name=names.get(user_id), is_owner=True, marks=row) for row in rows
        ], total
