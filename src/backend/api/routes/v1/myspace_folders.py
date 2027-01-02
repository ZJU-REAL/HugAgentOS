"""My Space · personal folders API.

Every route acts on the logged-in user's own space, taken from Depends(get_current_user);
accepting user_id from path/body is forbidden.
"""

from __future__ import annotations

from typing import Optional
from api.folder_batch_schemas import FolderBatchBody
from core.workspace.files.folder_batch import create_folder_batch
from core.foundation.db.models import UserFolder, UserShadow

from core.foundation.auth.backend import UserContext, get_current_user
from core.foundation.db.engine import get_db
from core.foundation.infra.exceptions import AppException, BadRequestError
from core.foundation.infra.responses import success_response
from core.workspace.files.spaces.folders import UserFolderService
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

router = APIRouter(prefix="/v1/myspace/folders", tags=["MySpace Folders"])


class CreateFolderBody(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    parent_folder_id: Optional[str] = None


class UpdateFolderBody(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=255)
    parent_folder_id: Optional[str] = None  # null means move to root


class MoveArtifactBody(BaseModel):
    artifact_id: str
    folder_id: Optional[str] = None  # null = root directory


def _service_owning(db: Session, folder_id: str, user_id: str) -> UserFolderService:
    """The folder service, once ``folder_id`` is known to belong to the user (404 otherwise)."""
    service = UserFolderService(db)
    if service.get_owned(folder_id, user_id) is None:
        raise AppException(code=40001, message="文件夹不存在", status_code=404)
    return service


def _ensure_ok(result) -> None:
    """Every failure is a 400, so the frontend toast can show the service message as is."""
    if not result.ok:
        raise BadRequestError(result.message)


@router.get("", summary="我的文件夹列表")
def list_folders(
    as_: Optional[str] = Query("tree", alias="as", description="tree | flat"),
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """列出当前用户个人空间的文件夹，as=tree 返回树结构、as=flat 返回扁平列表。"""
    service = UserFolderService(db)
    user_id = str(user.user_id)
    if as_ == "flat":
        return success_response(
            data={
                "items": [
                    {
                        "folder_id": f.folder_id,
                        "user_id": f.user_id,
                        "parent_folder_id": f.parent_folder_id,
                        "name": f.name,
                        "created_at": f.created_at.isoformat() if f.created_at else None,
                    }
                    for f in service.list_by_user(user_id)
                ]
            }
        )
    return success_response(data={"tree": service.get_tree(user_id)})


@router.get("/breadcrumb", summary="文件夹面包屑路径")
def get_breadcrumb(
    folder_id: str = Query(...),
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """返回指定个人文件夹从根到该节点的面包屑路径。仅限本人文件夹。"""
    user_id = str(user.user_id)
    service = _service_owning(db, folder_id, user_id)
    return success_response(data={"breadcrumb": service.get_breadcrumb(folder_id, user_id)})


@router.post("/batch", summary="批量创建个人文件夹")
def batch_create_folders(
    body: FolderBatchBody,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        folders = create_folder_batch(
            db,
            model=UserFolder,
            owner_model=UserShadow,
            owner_column="user_id",
            owner_id=str(user.user_id),
            actor=str(user.user_id),
            paths=body.paths,
            parent_folder_id=body.parent_folder_id,
        )
    except ValueError as exc:
        raise BadRequestError(str(exc)) from exc
    return success_response(data={"folders": folders})


@router.post("", summary="创建个人文件夹")
def create_folder(
    body: CreateFolderBody,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """在当前用户个人空间创建文件夹，可指定父文件夹。"""
    user_id = str(user.user_id)
    result = UserFolderService(db).create_folder(
        user_id=user_id,
        parent_folder_id=body.parent_folder_id,
        name=body.name,
        actor=user_id,
    )
    _ensure_ok(result)
    return success_response(data={"folder_id": result.folder_id}, message=result.message)


@router.patch("/{folder_id}", summary="重命名/移动个人文件夹")
def update_folder(
    folder_id: str,
    body: UpdateFolderBody,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """重命名个人文件夹或移动到新父文件夹（parent_folder_id=null 表示移到根）。仅限本人文件夹。"""
    user_id = str(user.user_id)
    service = _service_owning(db, folder_id, user_id)

    if body.name is not None:
        _ensure_ok(service.rename_folder(folder_id, body.name, actor=user_id))

    if "parent_folder_id" in body.model_fields_set:
        _ensure_ok(service.move_folder(folder_id, body.parent_folder_id, actor=user_id))

    return success_response(data={"folder_id": folder_id}, message="已更新")


@router.delete("/{folder_id}", summary="删除个人文件夹（级联）")
def delete_folder(
    folder_id: str,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """级联软删除个人文件夹及其内含文件，返回受影响文件数。仅限本人文件夹。"""
    user_id = str(user.user_id)
    service = _service_owning(db, folder_id, user_id)
    result, affected = service.delete_folder(folder_id, actor=user_id)
    _ensure_ok(result)
    return success_response(
        data={"folder_id": folder_id, "artifacts_affected": affected},
        message="文件夹及其内容已删除",
    )


@router.get("/{folder_id}/affected-count", summary="文件夹删除影响数预检")
def affected_count(
    folder_id: str,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """预检文件夹级联删除会影响多少文件（给前端 Modal 提示用）。"""
    user_id = str(user.user_id)
    service = _service_owning(db, folder_id, user_id)
    return success_response(data={"count": service.count_affected_artifacts(folder_id, user_id)})


@router.post("/move-artifact", summary="移动个人文件到文件夹")
def move_artifact_to_folder(
    body: MoveArtifactBody,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """把个人 artifact 移动到指定个人文件夹（folder_id=null → 根目录）。"""
    result = UserFolderService(db).move_artifact(
        body.artifact_id, body.folder_id, actor=str(user.user_id)
    )
    _ensure_ok(result)
    return success_response(
        data={"artifact_id": body.artifact_id, "folder_id": body.folder_id}, message=result.message
    )


@router.post("/copy-artifact", summary="复制个人文件到文件夹")
def copy_artifact_to_folder(
    body: MoveArtifactBody,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """把个人 artifact **复制**到指定个人文件夹（folder_id=null → 根目录），保留原件。"""
    result = UserFolderService(db).copy_artifact(
        body.artifact_id, body.folder_id, actor=str(user.user_id)
    )
    _ensure_ok(result)
    return success_response(
        data={"artifact_id": result.artifact_id, "folder_id": body.folder_id},
        message=result.message,
    )
