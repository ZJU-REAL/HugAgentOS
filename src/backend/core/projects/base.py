"""Personal-project service for Community Edition."""

from __future__ import annotations
from core.projects import project_names, personal_summary

import uuid
from core.infra.time import utc_now
from typing import Any, Dict, List, Optional, Tuple

from core.auth.edition import ProjectAccessInfo, ProjectPermissionLevel, resolve_project_permission
from core.db.models import Artifact, ChatSession, Project, ProjectFavorite, UserFolder, UserShadow
from fastapi import HTTPException
from sqlalchemy import and_, desc, func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from core.db.reserved_chats import ordinary_chat_filter


def _clean_name(name: Optional[str]) -> str:
    clean = (name or "").strip()
    if not clean:
        raise HTTPException(status_code=400, detail="项目名不能为空")
    if len(clean) > 120:
        raise HTTPException(status_code=400, detail="项目名过长（≤120 字）")
    return clean


def _new_project_id() -> str:
    return f"prj_{uuid.uuid4().hex[:16]}"


def _own_chats(user_id: str):
    """SQL clause for the user's live ordinary chats."""
    return and_(
        ChatSession.user_id == user_id,
        ChatSession.deleted_at.is_(None),
        ordinary_chat_filter(ChatSession.chat_id),
    )


class BaseProjectService:
    def __init__(self, db: Session):
        self.db = db

    def _folder_children(self, user_id: str) -> Dict[str, List[str]]:
        """Map parent folder id → child folder ids for one user's live folders (one query)."""
        children: Dict[str, List[str]] = {}
        for folder_id, parent_folder_id in (
            self.db.query(UserFolder.folder_id, UserFolder.parent_folder_id)
            .filter(
                UserFolder.user_id == user_id,
                UserFolder.deleted_at.is_(None),
            )
            .all()
        ):
            if parent_folder_id is not None:
                children.setdefault(parent_folder_id, []).append(folder_id)
        return children

    def _subtree_ids(
        self,
        root_id: str,
        user_id: str,
        children: Optional[Dict[str, List[str]]] = None,
    ) -> List[str]:
        if children is None:
            children = self._folder_children(user_id)
        out: List[str] = []
        stack = [root_id]
        seen: set[str] = set()
        while stack and len(seen) < 5000:
            folder_id = stack.pop()
            if folder_id in seen:
                continue
            seen.add(folder_id)
            out.append(folder_id)
            stack.extend(children.get(folder_id, ()))
        return out

    def _file_count(self, project: Project) -> int:
        if not project.linked_folder_id:
            return 0
        folder_ids = self._subtree_ids(project.linked_folder_id, project.owner_user_id)
        return int(
            self.db.query(func.count(Artifact.artifact_id))
            .filter(
                Artifact.user_id == project.owner_user_id,
                Artifact.user_folder_id.in_(folder_ids),
                Artifact.deleted_at.is_(None),
            )
            .scalar()
            or 0
        )

    def _owned_file_counts(self, user_id: str) -> Dict[str, int]:
        """Live files per folder of one user, so a project list does not count each project."""
        return {
            folder_id: int(count)
            for folder_id, count in self.db.query(Artifact.user_folder_id, func.count(Artifact.artifact_id))
            .filter(
                Artifact.user_id == user_id,
                Artifact.user_folder_id.isnot(None),
                Artifact.deleted_at.is_(None),
            )
            .group_by(Artifact.user_folder_id)
            .all()
        }

    def list_visible(
        self,
        user_id: str,
        *,
        q: Optional[str] = None,
        sort: str = "-last_activity_at",
        page: int = 1,
        page_size: int = 30,
    ) -> Tuple[List[Dict[str, Any]], int]:
        query = self.db.query(Project).filter(
            Project.kind.in_(["personal", "local"]),
            Project.owner_user_id == user_id,
            Project.deleted_at.is_(None),
        )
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
        projects = query.offset((page - 1) * page_size).limit(page_size).all()
        ids = [project.project_id for project in projects]
        favorite_ids = (
            {
                row[0]
                for row in self.db.query(ProjectFavorite.project_id)
                .filter(
                    ProjectFavorite.user_id == user_id,
                    ProjectFavorite.project_id.in_(ids),
                )
                .all()
            }
            if ids
            else set()
        )
        chat_counts = (
            {
                project_id: int(count)
                for project_id, count in self.db.query(
                    ChatSession.project_id, func.count(ChatSession.chat_id)
                )
                .filter(
                    ChatSession.project_id.in_(ids),
                    _own_chats(user_id),
                )
                .group_by(ChatSession.project_id)
                .all()
            }
            if ids
            else {}
        )
        folder_ids = [project.linked_folder_id for project in projects if project.linked_folder_id]
        folder_names = (
            {
                folder_id: name
                for folder_id, name in self.db.query(UserFolder.folder_id, UserFolder.name)
                .filter(UserFolder.folder_id.in_(folder_ids))
                .all()
            }
            if folder_ids
            else {}
        )
        # Every listed project is owned by user_id, so one map of folders and one of file
        # counts serve them all.
        children = self._folder_children(user_id) if folder_ids else {}
        counts = self._owned_file_counts(user_id) if folder_ids else {}

        def file_count(project: Project) -> int:
            if not project.linked_folder_id:
                return 0
            subtree = self._subtree_ids(project.linked_folder_id, user_id, children)
            return sum(counts.get(folder_id, 0) for folder_id in subtree)

        return [
            personal_summary.summarize(
                project,
                favorite=project.project_id in favorite_ids,
                folder_name=folder_names.get(project.linked_folder_id),
                file_count=file_count(project),
                chat_count=chat_counts.get(project.project_id, 0),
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
        clean = _clean_name(name)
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
            from core.projects.user_folders import UserFolderService

            folder_name = project_names.next_available_folder_name(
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
            user_id, clean, description, kind="personal", project_id=_new_project_id(),
            linked_folder_id=linked_folder_id, extra_data={},
        )

    def get_raw(self, project_id: str) -> Optional[Project]:
        return (
            self.db.query(Project)
            .filter(
                Project.project_id == project_id,
                Project.kind.in_(["personal", "local"]),
                Project.deleted_at.is_(None),
            )
            .first()
        )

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
        clean = _clean_name(name)
        path = (local_path or "").strip()
        if not path:
            raise HTTPException(status_code=400, detail="本地项目必须指定文件夹路径")
        if self._name_taken("local", user_id, clean):
            raise HTTPException(status_code=400, detail="同名本地项目已存在")

        project_id = _new_project_id()
        # Stable, filesystem-safe and unique per project: the sandbox ``local/<slug>`` mount name.
        slug = f"{project_names.slugify(clean)}-{project_id[-6:]}"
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
        folder = (
            self.db.query(UserFolder.name)
            .filter(UserFolder.folder_id == project.linked_folder_id)
            .first()
            if project.linked_folder_id
            else None
        )
        chat_count = int(
            self.db.query(func.count(ChatSession.chat_id))
            .filter(
                ChatSession.project_id == project_id,
                _own_chats(user_id),
            )
            .scalar()
            or 0
        )
        data = personal_summary.summarize(
            project,
            favorite=self._favorite(project_id, user_id) is not None,
            folder_name=folder[0] if folder else None,
            file_count=self._file_count(project),
            chat_count=chat_count,
        )

        from core.projects.instructions import ProjectInstructionsService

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
        admin_fields = {"name", "pinned", "icon_color"}
        edit_fields = {"description", "instructions", "memory_enabled", "memory_write_enabled"}
        for key in patch:
            if key in admin_fields and level != "admin":
                raise HTTPException(status_code=403, detail=f"仅项目管理员可修改 {key}")
            if key not in admin_fields | edit_fields:
                raise HTTPException(status_code=400, detail=f"不支持修改字段: {key}")
        if "name" in patch:
            clean = (patch["name"] or "").strip()
            if not clean or len(clean) > 120:
                raise HTTPException(status_code=400, detail="项目名不合法")
            if self._name_taken("personal", project.owner_user_id, clean, exclude_id=project_id):
                raise HTTPException(status_code=400, detail="同名项目已存在")
            project.name = clean
        if "description" in patch:
            project.description = (patch["description"] or "").strip() or None
        if "pinned" in patch:
            project.pinned = bool(patch["pinned"])
        if "icon_color" in patch:
            project.icon_color = (patch["icon_color"] or "").strip() or None
        if "memory_enabled" in patch or "memory_write_enabled" in patch:
            extra = dict(project.extra_data or {})
            for key in ("memory_enabled", "memory_write_enabled"):
                if key in patch:
                    extra[key] = bool(patch[key])
            project.extra_data = extra
        if "instructions" in patch:
            from core.projects.instructions import ProjectInstructionsService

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
        owner = self.db.query(UserShadow.username).filter(UserShadow.user_id == user_id).first()
        return [
            {
                "chat_id": row.chat_id,
                "title": row.title,
                "pinned": bool(row.pinned),
                "favorite": bool(row.favorite),
                "message_count": int(row.message_count or 0),
                "last_message_at": row.last_message_at.isoformat() if row.last_message_at else None,
                "updated_at": row.updated_at.isoformat() if row.updated_at else None,
                "created_at": row.created_at.isoformat() if row.created_at else None,
                "project_id": row.project_id,
                "owner_user_id": row.user_id,
                "owner_name": owner[0] if owner else None,
                "is_owner": True,
            }
            for row in rows
        ], total


__all__ = ["BaseProjectService"]
