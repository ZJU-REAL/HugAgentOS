"""Which live project a request may name."""

from __future__ import annotations

from typing import Optional

from core.foundation.auth.edition import resolve_project_permission
from core.foundation.db.models import Project
from fastapi import HTTPException
from sqlalchemy.orm import Session


def live_project(db: Session, project_id: str, *kinds: str) -> Optional[Project]:
    """The project unless it was deleted; ``kinds`` limits it to those kinds."""
    query = db.query(Project).filter(Project.project_id == project_id, Project.deleted_at.is_(None))
    if kinds:
        query = query.filter(Project.kind.in_(kinds))
    return query.first()


def permission_level(db: Session, user_id: str, project: Optional[Project]) -> str:
    """The user's level on a project, "none" for a missing one."""
    return resolve_project_permission(db, user_id, project) if project is not None else "none"


def require_visible_project(db: Session, user_id: str, project_id: str) -> Project:
    """Return the live project the user may see; otherwise 404 so existence never leaks."""
    project = live_project(db, project_id)
    if permission_level(db, user_id, project) == "none":
        raise HTTPException(status_code=404, detail="项目不存在或你无权访问")
    return project
