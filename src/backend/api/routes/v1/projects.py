"""Projects (Claude-style workspaces) API.

New design: strong project ↔ folder linkage
- Personal project ↔ user_folders (``linked_folder_id``)
- File operations no longer go through a separate table; they are essentially artifact browsing
  under a MySpace folder + uploads use the same OSS / Artifact storage as MySpace
- The "reference a file from MySpace" endpoint is gone — the folder-linkage redesign
  simplified it away at the root

Endpoints:

    GET    /v1/projects                      list (personal)
    POST   /v1/projects                      create (kind=personal|local; linked folder can be specified or auto-created)
    POST   /v1/projects/local/resolve        resolve a host directory to a local project (local mode only)
    GET    /v1/projects/{id}                 detail (with folder_name / capacity)
    PATCH  /v1/projects/{id}                 rename / description / pin / icon / instructions
    DELETE /v1/projects/{id}                 soft delete (admin only; does not delete the linked folder)
    POST   /v1/projects/{id}/favorite        star
    DELETE /v1/projects/{id}/favorite        unstar
    GET    /v1/projects/{id}/files           project file list (recursive linked-folder subtree)
    POST   /v1/projects/{id}/files/upload    direct upload (``filename`` may contain a path; subfolders auto-mkdir'd)
    DELETE /v1/projects/{id}/files/{artifact_id}  soft-delete the file from the project / MySpace
    PATCH  /v1/projects/{id}/instructions    update project instructions
    GET    /v1/projects/{id}/chats           the current user's chats within this project
"""

import mimetypes
import os
from typing import Literal, Optional
from urllib.parse import quote

from core.auth.backend import UserContext, get_current_user
from core.auth.edition import ProjectAccess, require_project_access
from core.config.local_mode import local_mode_enabled
from core.db.engine import get_db
from core.infra.responses import created_response, success_response
from core.projects.files import ProjectFileService
from core.projects.edition import ProjectService
from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    HTTPException,
    Query,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

router = APIRouter(prefix="/v1/projects", tags=["projects"])

# ── Request / Response models ────────────────────────────────────────────

from .project_schemas import CreateProjectBody, UpdateInstructionsBody, UpdateProjectBody

# ── List / Create / Helpers ──────────────────────────────────────────────

@router.get("", summary="列出可见项目")
def list_projects(
    q: Optional[str] = Query(None, description="按 name / description 模糊搜索"),
    sort: str = Query("-last_activity_at", description="-last_activity_at | name | created"),
    page: int = Query(1, ge=1),
    page_size: int = Query(30, ge=1, le=100),
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """分页列出当前用户可见的项目，支持关键词搜索与排序。"""
    from core.chat.operations.projects import list_projects as operation
    return operation(q=q, sort=sort, page=page, page_size=page_size, user=user, db=db)

@router.post("", status_code=status.HTTP_201_CREATED, summary="创建项目")
def create_project(
    body: CreateProjectBody,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """创建项目（kind=personal|local）。可指定已有挂钩文件夹，否则后端在根目录新建同名文件夹。"""
    svc = ProjectService(db)
    user_id = str(user.user_id)
    from core.projects.environment.service import ProjectEnvironmentService

    environment_service = ProjectEnvironmentService(db)
    environment = environment_service.validate(
        user_id, body.environment.model_dump() if body.environment else {}
    )
    with environment_service.creation_metadata(user_id, environment):
        if body.kind == "local":
            # 本地文件夹项目只在桌面本地部署（DEPLOY_PROFILE=local）可建，云端/Web 拒绝。
            if not local_mode_enabled():
                raise HTTPException(status_code=403, detail="本地项目仅在桌面本地模式下可用")
            if not body.local_path:
                raise HTTPException(status_code=400, detail="本地项目必须指定文件夹路径")
            project = svc.create_local(
                user_id,
                body.name,
                body.local_path,
                description=body.description,
                machine=body.local_machine,
            )
            return created_response(data=svc.get(project.project_id, user_id))
        project = svc.create_personal(
            user_id,
            body.name,
            body.description,
            linked_folder_id=body.linked_folder_id,
        )
        return created_response(data=svc.get(project.project_id, user_id))

class ResolveLocalProjectBody(BaseModel):
    path: str = Field(..., min_length=1, max_length=4096)
    create: bool = True
    name: Optional[str] = Field(None, min_length=1, max_length=120)
    # Also grant the folder read-write to the OS sandbox (the terminal client works in it).
    grant: bool = False

@router.post("/local/resolve", summary="按本机目录解析本地项目")
def resolve_local_project(
    body: ResolveLocalProjectBody,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """终端客户端用：按 realpath 匹配当前用户的本地项目，不存在且 create=true 时新建。

    非本机模式返回 404，云端 / Web 部署不暴露该端点。
    """
    if not local_mode_enabled():
        raise HTTPException(status_code=404, detail="Not Found")
    from core.projects.local_resolve import resolve_local_project as operation

    data = operation(
        db, ProjectService(db), str(user.user_id), body.path, create=body.create, name=body.name
    )
    if body.grant:
        from features.desktop.local.grants import ensure_workspace_grant

        ensure_workspace_grant(data["local_path"])
    return success_response(data=data)

# ── Detail / Update / Delete ─────────────────────────────────────────────

@router.get("/{project_id}", summary="项目详情")
def get_project(
    access: ProjectAccess = Depends(require_project_access("view")),
    db: Session = Depends(get_db),
):
    """获取项目详情，附带挂钩文件夹名称及容量（已用 / 上限）；项目不存在返回 404。"""
    from core.chat.operations.projects import get_project as operation
    return operation(access=access, db=db)

@router.patch("/{project_id}", summary="更新项目元信息 / instructions")
def update_project(
    body: UpdateProjectBody,
    access: ProjectAccess = Depends(require_project_access("edit")),
    db: Session = Depends(get_db),
):
    """更新项目元信息（名称 / 描述 / pin / 图标 / instructions / 项目级记忆开关）；需 edit 权限。"""
    svc = ProjectService(db)
    patch = {k: v for k, v in body.model_dump(exclude_unset=True).items()}
    data = svc.update(
        access.project.project_id,
        access.user_id,
        patch,
        level=access.level,
        is_owner=access.is_owner,
    )
    if data is None:
        raise HTTPException(status_code=404, detail="项目不存在")
    return success_response(data=data, message="已更新")

@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT, summary="软删项目")
def delete_project(
    access: ProjectAccess = Depends(require_project_access("admin", owner_only=True)),
    db: Session = Depends(get_db),
):
    """软删项目（仅项目创建人），不删除挂钩文件夹及其文件。"""
    svc = ProjectService(db)
    svc.soft_delete(access.project.project_id, access.user_id)
    return success_response(message="已删除")

# ── Favorite ──────────────────────────────────────────────────────────────

@router.post("/{project_id}/favorite", summary="收藏项目")
def favorite_project(
    access: ProjectAccess = Depends(require_project_access("view")),
    db: Session = Depends(get_db),
):
    """收藏（star）当前项目。"""
    svc = ProjectService(db)
    svc.toggle_favorite(access.project.project_id, access.user_id, on=True)
    return success_response(data={"favorite": True})

@router.delete("/{project_id}/favorite", summary="取消收藏")
def unfavorite_project(
    access: ProjectAccess = Depends(require_project_access("view")),
    db: Session = Depends(get_db),
):
    """取消收藏当前项目。"""
    svc = ProjectService(db)
    svc.toggle_favorite(access.project.project_id, access.user_id, on=False)
    return success_response(data={"favorite": False})

# ── Instructions ──────────────────────────────────────────────────────────

@router.patch("/{project_id}/instructions", summary="更新项目指令（system prompt 末段注入）")
def update_instructions(
    body: UpdateInstructionsBody,
    access: ProjectAccess = Depends(require_project_access("edit")),
    db: Session = Depends(get_db),
):
    """更新项目指令（instructions），会注入到 system prompt 末段；需 edit 权限。"""
    svc = ProjectService(db)
    data = svc.update(
        access.project.project_id,
        access.user_id,
        {"instructions": body.instructions, "instructions_revision": body.instructions_revision},
        level=access.level,
    )
    if data is None:
        raise HTTPException(status_code=404, detail="项目不存在")
    return success_response(data=data, message="项目指令已更新")

# ── Files (based on the linked-folder subtree) ──────────────────────────────

@router.get("/{project_id}/files", summary="项目文件列表（递归挂钩文件夹子树）")
def list_project_files(
    folder: str = Query("", description="分页时：列出这个文件夹（相对项目根）里直接的文件和子文件夹"),
    q: Optional[str] = Query(None, max_length=200, description="分页时：按路径搜索全部文件夹里的文件"),
    offset: int = Query(0, ge=0),
    limit: Optional[int] = Query(None, ge=1, le=500, description="给出时分页返回；不给时返回全部文件"),
    access: ProjectAccess = Depends(require_project_access("view")),
    db: Session = Depends(get_db),
):
    """列出项目文件。本地项目遍历本机真实文件夹；云端项目遍历挂钩文件夹子树。

    给出 ``limit`` 时只返回一页（见 ``page_project_files``），资料栏边滚动边加载；
    不给时保持原来的全量列表。
    """
    from core.projects.files import page_project_files

    def paged(items: list[dict], extra: dict) -> dict:
        return {**page_project_files(items, folder=folder, query=q, offset=offset, limit=limit), **extra}

    if access.project.kind == "local":
        from core.sandbox.workspace.mounts import list_local_files

        local = (access.project.extra_data or {}).get("local") or {}
        raw = list_local_files(local.get("path") or "")
        pid = access.project.project_id
        # 对齐云端项目文件的条目形态（ProjectFileItem），download_url 指向本地文件
        # 原始内容端点，前端预览/下载直接可用；artifact_id 复用相对路径（本地文件
        # 没有 artifact，删除入口在前端对本地项目隐藏）。
        items = []
        for f in raw:
            rel = f["path"]
            mime = mimetypes.guess_type(f["name"])[0] or "application/octet-stream"
            items.append(
                {
                    "id": rel,
                    "artifact_id": rel,
                    "name": rel,
                    "title": f["name"],
                    "mime_type": mime,
                    "size_bytes": f["size"],
                    "download_url": f"/v1/projects/{pid}/local-files/raw?path={quote(rel)}",
                    "type": "image" if mime.startswith("image/") else "document",
                    "folder_path": rel.rsplit("/", 1)[0] if "/" in rel else "",
                    "created_at": f.get("mtime"),
                }
            )
        return success_response(data=paged(items, {"local_path": local.get("path")}))
    pf_svc = ProjectFileService(db)
    listing = pf_svc.list_files(access.project)
    # One walk of the folder serves both the listing and the capacity figure.
    return success_response(
        data=paged(
            listing.items,
            {
                "capacity_used": pf_svc.capacity_used(access.project, listing.items),
                "capacity_limit": pf_svc.capacity_limit(),
            },
        )
    )

@router.get("/{project_id}/local-files/raw", summary="读取本地项目文件原始内容（预览 / 下载）")
async def get_local_project_file(
    path: str = Query(..., description="项目根目录下的相对路径（POSIX 分隔符）"),
    access: ProjectAccess = Depends(require_project_access("view")),
):
    """流式返回本地项目文件夹内某个文件的原始内容（inline，供前端预览与下载）。

    仅本地项目 + 桌面本地模式可用；路径经 realpath 归一后必须仍落在项目根目录内，
    杜绝 ``..`` / 符号链接越界读取。
    """
    full = _local_project_file_path(path, access)
    mime = mimetypes.guess_type(full)[0] or "application/octet-stream"
    return FileResponse(full, media_type=mime)

@router.get("/{project_id}/local-files/location", summary="获取本地项目文件及所在文件夹")
async def get_local_project_file_location(
    path: str = Query(...),
    access: ProjectAccess = Depends(require_project_access("view")),
):
    full = _local_project_file_path(path, access)
    return success_response(data={"path": full, "folder_path": os.path.dirname(full)})

@router.get("/{project_id}/local-files/raw/preview", summary="预览本地项目 Office 文件")
def preview_local_project_file(
    background_tasks: BackgroundTasks,
    path: str = Query(...),
    format: str = Query("pdf"),
    access: ProjectAccess = Depends(require_project_access("view")),
):
    from api.routes.files import render_office_file

    if format != "pdf":
        raise HTTPException(status_code=400, detail="Unsupported preview format")
    full = _local_project_file_path(path, access)
    return render_office_file(full, "project-preview", background_tasks)

def _local_project_file_path(path: str, access: ProjectAccess) -> str:
    if access.project.kind != "local" or not local_mode_enabled():
        raise HTTPException(status_code=404, detail="文件不存在")
    local = (access.project.extra_data or {}).get("local") or {}
    root = os.path.realpath(os.path.expanduser((local.get("path") or "").strip()))
    if not root or not os.path.isdir(root):
        raise HTTPException(status_code=404, detail="本地项目文件夹不存在或不可访问")
    full = os.path.realpath(os.path.join(root, path))
    if full != root and not full.startswith(root + os.sep):
        raise HTTPException(status_code=403, detail="路径越界")
    if not os.path.isfile(full):
        raise HTTPException(status_code=404, detail="文件已移动或删除")
    return full

class SourceFileBody(BaseModel):
    path: str = Field(..., min_length=1, max_length=1024)
    content: str = Field(..., max_length=1048576)
    revision: str = Field(..., max_length=64)

@router.get("/{project_id}/source", summary="读取项目源码")
def read_project_source(
    path: str = Query(..., min_length=1, max_length=1024),
    access: ProjectAccess = Depends(require_project_access("view")),
    db: Session = Depends(get_db),
):
    from core.projects.source import ProjectSourceService

    return success_response(
        data=ProjectSourceService(db).read(access.project.project_id, access.user_id, path)
    )

@router.put("/{project_id}/source", summary="保存项目源码")
def write_project_source(
    body: SourceFileBody,
    access: ProjectAccess = Depends(require_project_access("edit")),
    db: Session = Depends(get_db),
):
    from core.projects.source import ProjectSourceService

    data = ProjectSourceService(db).write_files(
        access.project.project_id,
        access.user_id,
        [(body.path, body.content.encode("utf-8"))],
        revisions={body.path: body.revision},
    )
    return success_response(data=data[0])

@router.post("/{project_id}/files/upload", summary="直传文件到项目（写入挂钩文件夹）")
def upload_project_file(
    file: UploadFile = File(...),
    access: ProjectAccess = Depends(require_project_access("edit")),
    db: Session = Depends(get_db),
):
    """直传文件到项目挂钩文件夹（filename 含路径时自动创建子文件夹）；需 edit 权限。"""
    if not file.filename:
        raise HTTPException(status_code=400, detail="文件名不能为空")
    contents = file.file.read()
    if not contents:
        raise HTTPException(status_code=400, detail="文件内容为空")
    # Same per-file cap as the user's other uploads; unset = none.
    from core.auth.capabilities import enforce_upload_limit
    enforce_upload_limit(db, access.user_id, "my_space_upload_limit_mb", len(contents), "项目")
    pf_svc = ProjectFileService(db)
    data = pf_svc.upload(
        access.project,
        access.user_id,
        contents,
        file.filename,
        file.content_type,
    )
    ProjectService(db).touch_activity(access.project.project_id)
    return created_response(data=data, message="上传成功")

@router.delete("/{project_id}/files/{file_path:path}", summary="删除项目目录内的文件")
def remove_project_file(
    file_path: str,
    access: ProjectAccess = Depends(require_project_access("edit")),
    db: Session = Depends(get_db),
):
    ProjectFileService(db).delete(access.project.project_id, access.user_id, file_path)
    return success_response(message="已删除")

# ── Chats within a project ───────────────────────────────────────────────

@router.get("/{project_id}/chats", summary="项目内的会话列表")
def list_project_chats(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    scope: Literal["all", "mine", "shared"] = Query(
        "all",
        description="all=自己+共享给我的；mine=仅我创建；shared=仅他人共享给我的",
    ),
    access: ProjectAccess = Depends(require_project_access("view")),
    db: Session = Depends(get_db),
):
    """列出当前用户在项目内的会话。"""
    from core.chat.operations.projects import list_project_chats as operation
    return operation(page=page, page_size=page_size, scope=scope, access=access, db=db)
