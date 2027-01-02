"""Per-user credentials bound immutably to one project."""

from api.routes.v1._scoped_api_keys import (
    ScopedApiKeyCreateRequest as CreateProjectApiKeyRequest,
    ScopedApiKeyToggleRequest as ToggleProjectApiKeyRequest,
    create_scoped_key,
    list_scoped_keys,
    require_api_key_capability,
    reveal_scoped_key,
    revoke_scoped_key,
    toggle_scoped_key,
)
from core.foundation.auth.backend import UserContext, get_current_user
from core.foundation.auth.capabilities import resolve_user_capabilities
from core.foundation.db.engine import get_db
from core.workspace.projects.api import require_project_key_access
from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

router = APIRouter(prefix="/v1/projects", tags=["Project API Keys"])


def _manager(
    project_id: str,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_api_key_capability(db, user.user_id, resolve_capabilities=resolve_user_capabilities)
    require_project_key_access(db, user.user_id, project_id)
    return user


@router.get("/{project_id}/api-keys", summary="当前账号的项目 API Key")
def list_keys(project_id: str, user: UserContext = Depends(_manager), db: Session = Depends(get_db)):
    return list_scoped_keys(db, user.user_id, scope_field="project_id", project_id=project_id)


@router.post("/{project_id}/api-keys", status_code=201, summary="申请项目专属 API Key")
def create_key(
    project_id: str,
    body: CreateProjectApiKeyRequest,
    response: Response,
    user: UserContext = Depends(_manager),
    db: Session = Depends(get_db),
):
    return create_scoped_key(db, user.user_id, body, response, scope_field="project_id", project_id=project_id)


@router.get("/{project_id}/api-keys/{key_id}/reveal", summary="复制项目 API Key")
def reveal_key(
    project_id: str,
    key_id: str,
    response: Response,
    user: UserContext = Depends(_manager),
    db: Session = Depends(get_db),
):
    return reveal_scoped_key(db, user.user_id, key_id, response, scope_field="project_id", project_id=project_id)


@router.patch("/{project_id}/api-keys/{key_id}", summary="启停项目 API Key")
async def toggle_key(
    project_id: str,
    key_id: str,
    body: ToggleProjectApiKeyRequest,
    user: UserContext = Depends(_manager),
):
    return await toggle_scoped_key(user.user_id, key_id, body.enabled, scope_field="project_id", project_id=project_id)


@router.delete("/{project_id}/api-keys/{key_id}", summary="撤销项目 API Key")
async def revoke_key(project_id: str, key_id: str, user: UserContext = Depends(_manager)):
    return await revoke_scoped_key(user.user_id, key_id, project_id=project_id)
