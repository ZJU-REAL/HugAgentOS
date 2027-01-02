"""Visitor downloads of the files frozen into a chat share.

The share link is the credential: no login, and only while the share is open
(not expired, not revoked). A file is served only if it is in the share's frozen
list, so a visitor cannot reach the sharer's other files with this link, and
revoking the share closes its files with it.
"""

from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Query
from fastapi.responses import FileResponse

from core.chat.sharing import store as share_store
from core.chat.sharing.snapshot import frozen_file, shared_file_entry
from core.foundation.db.threads import run_in_session
from core.foundation.infra.exceptions import AppException
from core.foundation.infra.logging import get_logger

router = APIRouter(prefix="/v1/chat-shares", tags=["Chat Shares"])
logger = get_logger(__name__)

# Shown in the browser tab rather than downloaded. Everything else downloads:
# this route is public and on the app's origin, so an HTML or SVG file opened
# inline would run its scripts as the app.
_INLINE_MIME_PREFIXES = ("image/png", "image/jpeg", "image/gif", "image/webp", "application/pdf")


def _gone(message: str = "链接已失效") -> AppException:
    return AppException(code=40001, message=message, status_code=404)


def _file_response(db, file_id: str, entry: dict, inline: bool, background_tasks: BackgroundTasks) -> FileResponse:
    from api.routes.files import _build_direct_download_response
    from core.workspace.files.artifacts.lookup import find_artifact_item

    item = find_artifact_item(file_id, db)
    metadata = (item or {}).get("metadata") or {}
    if item is None or metadata.get("deleted"):
        raise _gone("文件已被删除，分享页无法再打开它")
    item = frozen_file(entry) or item
    mime = str(item.get("mime_type") or "").lower()
    response = _build_direct_download_response(
        item=item,
        file_id=file_id,
        inline=inline and mime.startswith(_INLINE_MIME_PREFIXES),
        background_tasks=background_tasks,
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@router.get("/{share_id}/files/{file_id}", summary="下载会话分享中的文件")
async def download_shared_file(
    share_id: str,
    file_id: str,
    background_tasks: BackgroundTasks,
    inline: bool = Query(False, description="图片与 PDF 在浏览器中直接打开；其他类型总是下载"),
):
    """按分享链接下载其中的输出文件（公开访问，无需登录）。

    分享已过期、已撤销，或文件不在这份分享里，一律返回 404；原文件被删除后同样返回 404。
    """
    payload = await share_store.load_open_payload(share_id)
    if payload is None:
        raise _gone()
    entry = shared_file_entry(payload, file_id)
    if entry is None:
        raise _gone("这份分享里没有这个文件")
    response = await run_in_session(_file_response, file_id, entry, inline, background_tasks)
    logger.info(
        "chat_share_file_download",
        share_id=share_id,
        file_id=file_id,
        filename=Path(str(entry.get("name") or "")).name,
    )
    return response
