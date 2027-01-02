"""File download and preview API routes.

Every route here needs a signed-in caller, resolved before the file is looked up, so a
refused request does not tell whether the file exists. Visitors without an account use
routes with a credential of their own, such as a chat share (``v1/chat_share_files.py``).
"""

import logging
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

from api.routes.file_archive import router as archive_router
from core.foundation.auth.backend import UserContext, require_auth
from core.foundation.config.local_mode import local_mode_enabled
from core.foundation.db.engine import get_db
from core.foundation.db.repository import AuditLogRepository
from core.foundation.infra.exceptions import StorageError
from core.foundation.infra.host_os.proc import no_window_kwargs
from core.workspace.files.artifacts.local_reference import is_registered_reference
from core.workspace.files.artifacts.lookup import find_artifact_item
from core.workspace.files.content.office import find_libreoffice_binary
from core.workspace.files.content.office_preview_cache import cached_office_pdf
from core.workspace.files.edition import can_access_artifact_metadata
from core.workspace.files.storage import get_storage
from core.workspace.files.storage.local import LocalStorageBackend
from core.workspace.files.storage.ranged import stored_file_response
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from features.desktop.api.local_file_actions import router as local_actions_router
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/files", tags=["files"])
router.include_router(archive_router)
router.include_router(local_actions_router)

OFFICE_PREVIEW_EXTENSIONS = {".doc", ".docx", ".rtf", ".odt", ".ppt", ".pptx", ".odp"}
OFFICE_PREVIEW_MIME_MARKERS = (
    "wordprocessingml", "msword", "presentationml", "powerpoint",
    "opendocument.text", "opendocument.presentation", "application/rtf",
)


def _load_artifact_item(file_id: str, db: Session) -> dict[str, Any]:
    item = find_artifact_item(file_id, db)
    if item is None:
        raise HTTPException(status_code=404, detail=f"File not found: {file_id}")
    return item


def _record_audit(
    *, user: UserContext, db: Session, action: str, file_id: str,
    item: dict[str, Any], status: str, details: Optional[dict[str, Any]] = None,
) -> None:
    try:
        AuditLogRepository(db).create({
            "user_id": user.user_id, "action": action, "resource_type": "artifact",
            "resource_id": file_id, "status": status, "details": details or {},
        })
    except Exception as exc:
        logger.warning("Failed to create audit log for %s: %s", action, exc)


def _authorize_access(
    *, item: dict[str, Any], file_id: str, user: UserContext, db: Session, denied_action: str,
) -> None:
    metadata = item.get("metadata") or {}
    if can_access_artifact_metadata(db, str(user.user_id), metadata):
        return

    try:
        AuditLogRepository(db).log_denial(
            user_id=user.user_id,
            action=denied_action,
            reason="access_denied",
            resource_type="artifact",
            resource_id=file_id,
        )
    except Exception as exc:
        logger.warning("Failed to create audit log for %s: %s", denied_action, exc)
    raise HTTPException(status_code=403, detail="Access denied: you don't own this file")


@router.get("/{file_id}/local-path", summary="获取本机文件及所在文件夹")
def local_file_location(file_id: str, user: UserContext = Depends(require_auth()), db: Session = Depends(get_db)):
    if not local_mode_enabled():
        raise HTTPException(status_code=404, detail="本机文件操作不可用")
    item = _load_artifact_item(file_id, db)
    meta = item.get("metadata") or {}
    if meta.get("deleted"):
        raise HTTPException(status_code=404, detail="文件已移动或删除")
    _authorize_access(item=item, file_id=file_id, user=user, db=db, denied_action="file.open.denied")
    if is_registered_reference(item):
        path = Path(item["path"])
        return {"path": str(path), "folder_path": str(path.parent)}
    storage = get_storage()
    if not isinstance(storage, LocalStorageBackend):
        raise HTTPException(status_code=409, detail="文件不在本机存储中")
    try:
        key = item.get("storage_key") or (
            str(Path(item["path"]).resolve().relative_to(storage.base_path.resolve())) if item.get("path") else None
        )
        if not key:
            raise FileNotFoundError
        path = storage.resolve_file_path(str(key))
    except (ValueError, OSError):
        raise HTTPException(status_code=404, detail="文件已移动或删除") from None
    return {"path": str(path), "folder_path": str(path.parent)}


def _cleanup_path(path: str) -> None:
    try:
        target = Path(path)
        if target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
        elif target.exists():
            target.unlink(missing_ok=True)
    except Exception as exc:
        logger.warning("Failed to clean up temp path %s: %s", path, exc)


def _prepare_local_file(*, item: dict[str, Any], file_id: str, background_tasks: BackgroundTasks) -> str:
    storage_key, local_path = item.get("storage_key"), item.get("path")
    if local_path and Path(str(local_path)).is_file():
        return str(local_path)
    if not storage_key:
        if not local_path:
            raise HTTPException(status_code=500, detail="File path not available")
        return str(local_path)
    temp_dir = tempfile.mkdtemp(prefix=f"artifact_{file_id}_")
    temp_path = Path(temp_dir) / (Path(str(item.get("name", file_id))).name or file_id)
    try:
        get_storage().download(storage_key, str(temp_path))
    except StorageError as exc:
        _cleanup_path(temp_dir)
        logger.error("Failed to download file from storage: %s", exc)
        raise HTTPException(status_code=500, detail=f"Failed to download file: {exc}")
    background_tasks.add_task(_cleanup_path, temp_dir)
    return str(temp_path)


def _is_office_previewable(item: dict[str, Any]) -> bool:
    ext = Path(str(item.get("name", ""))).suffix.lower()
    mime = str(item.get("mime_type", "")).lower()
    return ext in OFFICE_PREVIEW_EXTENSIONS or any(m in mime for m in OFFICE_PREVIEW_MIME_MARKERS)


def _convert_office_to_pdf(source_path: str, file_id: str) -> tuple[str, str]:
    libreoffice = find_libreoffice_binary()
    if not libreoffice:
        raise RuntimeError(
            "LibreOffice 未安装，无法预览 Office 文档。请重新运行一键安装器并选择安装，"
            "或安装 libreoffice-impress/libreoffice-writer 后重启服务。"
        )
    temp_dir = tempfile.mkdtemp(prefix=f"office_preview_{file_id}_")
    source = Path(source_path)
    staged = Path(temp_dir) / (source.name or file_id)
    shutil.copy2(source, staged)
    cmd = [
        libreoffice, f"-env:UserInstallation={(Path(temp_dir) / 'lo-profile').resolve().as_uri()}",
        "--headless", "--convert-to", "pdf", "--outdir", temp_dir, str(staged),
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=120, **no_window_kwargs())
    except FileNotFoundError as exc:
        _cleanup_path(temp_dir)
        raise RuntimeError("LibreOffice 命令不可用，无法预览 Office 文档。请重新运行一键安装器后重启服务。") from exc
    except subprocess.TimeoutExpired as exc:
        _cleanup_path(temp_dir)
        raise RuntimeError("Office 文档预览转换超时") from exc

    pdf_path = staged.with_suffix(".pdf")
    if not pdf_path.exists():
        if generated := sorted(Path(temp_dir).glob("*.pdf")):
            pdf_path = generated[0]
    if result.returncode != 0 or not pdf_path.exists():
        stderr = (result.stderr or result.stdout or "").strip()
        _cleanup_path(temp_dir)
        raise RuntimeError(f"Office 文档预览转换失败: {(stderr or 'unknown error')[:300]}")
    return str(pdf_path), temp_dir


def _build_direct_download_response(
    *, item: dict[str, Any], file_id: str, inline: bool, background_tasks: BackgroundTasks,
    range_header: Optional[str] = None,
) -> Response:
    storage_key, local_path = item.get("storage_key"), item.get("path")
    if range_header and storage_key and not (local_path and Path(str(local_path)).is_file()):
        return _stored_range_response(item, file_id, str(storage_key), inline, range_header)
    return FileResponse(
        path=_prepare_local_file(item=item, file_id=file_id, background_tasks=background_tasks),
        media_type=str(item.get("mime_type", "application/octet-stream")),
        filename=str(item.get("name", file_id)),
        content_disposition_type="inline" if inline else "attachment",
        headers={"Cache-Control": "no-store"},
    )


def _requested_range(request: Optional[Request]) -> Optional[str]:
    """The Range header; a conditional one is left to FileResponse, which knows the validators."""
    if request is None or "if-range" in request.headers:
        return None
    return request.headers.get("range")


def _stored_range_response(
    item: dict[str, Any], file_id: str, storage_key: str, inline: bool, range_header: str,
) -> Response:
    """Part of a file straight from storage: a player asks again on every seek, and copying the
    whole file here first took longer than the seek."""
    storage, filename = get_storage(), str(item.get("name", file_id))
    try:
        info = storage.stat_object(storage_key)
        if info is None or info.is_directory:
            raise StorageError(operation="download", error=f"File not found: {storage_key}")
        encoded = quote(filename)
        named = f'filename="{filename}"' if encoded == filename else f"filename*=utf-8''{encoded}"
        return stored_file_response(
            storage, storage_key, info.size, range_header,
            media_type=str(item.get("mime_type", "application/octet-stream")),
            headers={
                "Content-Disposition": f"{'inline' if inline else 'attachment'}; {named}",
                "Cache-Control": "no-store",
            },
        )
    except Exception as exc:
        logger.error("Failed to download file from storage: %s", exc)
        raise HTTPException(status_code=500, detail=f"Failed to download file: {exc}")


@router.get("/{file_id}", summary="下载生成的文件")
def download_file(
    file_id: str,
    background_tasks: BackgroundTasks,
    request: Request = None,
    mode: str = Query("direct", description="Download mode: direct or presigned"),
    inline: bool = Query(False, description="If true, serve for inline display (Content-Disposition: inline)"),
    user: UserContext = Depends(require_auth()),
    db: Session = Depends(get_db),
):
    """下载由 Agent 生成的附件文件（支持 direct 直接下载或 presigned 签名 URL）。"""
    item = _load_artifact_item(file_id, db)
    _authorize_access(item=item, file_id=file_id, user=user, db=db, denied_action="file.download.denied")
    filename = str(item.get("name", file_id))
    _record_audit(
        user=user, db=db, action="file.download", file_id=file_id, item=item, status="success",
        details={"mode": mode, "filename": filename, "size": item.get("size", 0)},
    )
    if mode != "presigned":
        db.commit()  # no transaction stays open while the file is sent
        return _build_direct_download_response(
            item=item, file_id=file_id, inline=inline, background_tasks=background_tasks,
            range_header=_requested_range(request),
        )

    storage_key = item.get("storage_key")
    if not storage_key:
        return JSONResponse({"url": f"/files/{file_id}", "expires_in": 900, "filename": filename, "note": "Local artifact, using direct download URL"})
    try:
        data: dict[str, Any] = {"url": get_storage().generate_presigned_url(storage_key, expires_in=900), "expires_in": 900, "filename": filename}
        if os.getenv("STORAGE_TYPE", "local").lower() == "local":
            data["note"] = "Local storage - file:// URL provided for development"
        return JSONResponse(data)
    except StorageError as exc:
        logger.error("Failed to generate presigned URL: %s", exc)
        return JSONResponse({"url": f"/files/{file_id}", "expires_in": 900, "filename": filename, "note": "Failed to generate presigned URL, using direct download URL"})


@router.get("/{file_id}/preview", summary="预览 Office 文件")
def preview_file(
    file_id: str,
    background_tasks: BackgroundTasks,
    format: str = Query("pdf", description="Preview format, currently only pdf is supported"),
    user: UserContext = Depends(require_auth()),
    db: Session = Depends(get_db),
):
    """将 Office 文件经 LibreOffice 转为可在浏览器内联预览的 PDF。"""
    if format != "pdf":
        raise HTTPException(status_code=400, detail="Unsupported preview format")
    item = _load_artifact_item(file_id, db)
    _authorize_access(item=item, file_id=file_id, user=user, db=db, denied_action="file.preview.denied")
    if not _is_office_previewable(item):
        raise HTTPException(status_code=400, detail="Only Word (DOC/DOCX/RTF/ODT) and PowerPoint (PPT/PPTX/ODP) files support preview")
    db.commit()  # the download and the conversion may take minutes; no transaction waits for them
    source_path = _prepare_local_file(item=item, file_id=file_id, background_tasks=background_tasks)
    response = render_office_file(
        source_path, file_id, background_tasks,
        filename=str(item.get("name", file_id)), mime_type=str(item.get("mime_type", "")),
    )
    _record_audit(
        user=user, db=db, action="file.preview", file_id=file_id, item=item, status="success",
        details={"format": format, "filename": item.get("name", file_id), "size": item.get("size", 0)},
    )
    return response


def render_office_file(
    source_path: str, file_id: str, background_tasks: BackgroundTasks, *,
    filename: Optional[str] = None, mime_type: str = "",
) -> FileResponse:
    """Render a file after the caller has resolved and authorized its original path."""
    name = filename or Path(source_path).name
    if not _is_office_previewable({"name": name, "mime_type": mime_type}):
        raise HTTPException(status_code=400, detail="仅支持 Office 文件预览")
    try:
        pdf_path, temp_dir = cached_office_pdf(source_path, file_id, _convert_office_to_pdf)
    except RuntimeError as exc:
        logger.error("Failed to render Office preview for %s: %s", file_id, exc)
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    background_tasks.add_task(_cleanup_path, temp_dir)
    return FileResponse(
        path=pdf_path, media_type="application/pdf", filename=f"{Path(name).stem}.pdf",
        content_disposition_type="inline", headers={"Cache-Control": "no-store"},
    )
