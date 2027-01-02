"""Desktop client support endpoints — update manifest distribution + installer download."""

import asyncio
import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse

from features.desktop.bridge.release_events import ReleaseEvents
from core.foundation.infra.logging import get_logger

logger = get_logger(__name__)

router = APIRouter(prefix="/v1/desktop", tags=["Desktop"])

# Set only by the bundled nginx's release-download location, which serves
# `_RELEASE_ACCEL_PREFIX` from a read-only mount of the release directory and falls back to
# this endpoint (without the header) when its mount lacks the file. See default.conf.template.
_RELEASE_ACCEL_HEADER = "x-desktop-release-accel"
_RELEASE_ACCEL_PREFIX = "/_desktop_release/"

def _release_dir() -> Path:
    return Path(os.getenv("DESKTOP_RELEASE_DIR", "/app/storage/desktop_release"))

def _download_base(request: Request) -> str:
    proto = request.headers.get("x-forwarded-proto")
    host = request.headers.get("x-forwarded-host") or request.headers.get("host")
    if proto and host:
        base = f"{proto}://{host}"
    else:
        base = str(request.base_url).rstrip("/")
    # All backend /v1/* routes are exposed under the /api prefix via nginx; downloads use the same prefix.
    return f"{base.rstrip('/')}/api/v1/desktop/download"

@router.get("/latest.json", summary="桌面客户端更新清单（公开，供桌面端更新器拉取）")
def latest_manifest(request: Request) -> Response:
    """返回 target/arch 指定平台的最新可用版本。
    - 缺 target/arch、发布目录/清单不存在、或该平台未发布 → 204（updater 视为「无可用更新」，静默不打扰）。
    - `platforms.*.url` 若是裸文件名/相对路径，改写为本机 download 接口的绝对地址。
    """
    no_update = Response(status_code=204, headers={"Cache-Control": "no-store"})
    target = request.query_params.get("target")
    arch = request.query_params.get("arch")
    if not target or not arch:
        return no_update
    platform = f"{target}-{arch}"
    index_path = _release_dir() / "release-index.json"
    manifest_path = index_path if index_path.is_file() else _release_dir() / "latest.json"
    if not manifest_path.is_file():
        # No release configured → explicitly tell the updater "no update".
        return no_update
    try:
        manifest: Any = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("[desktop] %s 解析失败: %s", manifest_path.name, exc)
        return no_update
    if manifest_path == index_path:
        manifest = (manifest.get("latest") or {}).get(platform) if isinstance(manifest, dict) else None
    spec = (manifest.get("platforms") or {}).get(platform) if isinstance(manifest, dict) else None
    if not isinstance(spec, dict):
        return no_update
    manifest["platforms"] = {platform: spec}
    # Only rewrite bare filenames that are not absolute http(s); absolute URLs are kept as-is.
    # `installer` is the offline first-install package published next to a slim update.
    base = _download_base(request)
    for holder in (spec, spec.get("installer")):
        url = holder.get("url") if isinstance(holder, dict) else None
        if isinstance(url, str) and url and not url.lower().startswith(("http://", "https://")):
            holder["url"] = f"{base}/{url.lstrip('/')}"
    return JSONResponse(content=manifest, headers={"Cache-Control": "no-store"})

@router.get("/events", summary="桌面版本发布通知（公开，仅通知清单变化）")
async def release_events(request: Request) -> StreamingResponse:
    # Application state keeps one observer per worker, not one polling loop per client.
    observer = getattr(request.app.state, "desktop_release_events", None)
    if observer is None:
        observer = ReleaseEvents(_release_dir())
        request.app.state.desktop_release_events = observer

    async def stream():
        async with observer.subscribe() as queue:
            while True:
                try:
                    revision = await asyncio.wait_for(queue.get(), timeout=15)
                    yield "event: release\ndata: " + json.dumps({"revision": revision}) + "\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
    return StreamingResponse(stream(), media_type="text/event-stream", headers={
        "Cache-Control": "no-store, no-transform",
        "X-Accel-Buffering": "no",
        "Content-Encoding": "identity",
    })

@router.get("/download/{filename}", summary="桌面安装包下载（公开）")
async def download_installer(filename: str, request: Request) -> Response:
    """按文件名从发布目录返回安装包。做严格的路径穿越防护。
    经 nginx 转发时只做校验，文件交给 nginx 直接发送（X-Accel-Redirect），大文件不占后端 worker；
    nginx 与直连都支持 Range，客户端可断点续传。
    """
    # Allow only the final filename; reject any path separators/traversal.
    safe_name = Path(filename).name
    if safe_name != filename or safe_name in ("", ".", ".."):
        return Response(status_code=404)
    file_path = _release_dir() / safe_name
    # Second layer of protection: after resolution the path must still be inside the release directory.
    try:
        release_root = _release_dir().resolve()
        resolved = file_path.resolve()
        resolved.relative_to(release_root)
    except (ValueError, OSError):
        return Response(status_code=404)
    if not resolved.is_file():
        return Response(status_code=404)
    if request.headers.get(_RELEASE_ACCEL_HEADER) == "1":
        return Response(headers={
            "X-Accel-Redirect": _RELEASE_ACCEL_PREFIX + quote(safe_name),
            "Content-Type": "application/octet-stream",
            "Content-Disposition": f"attachment; filename*=utf-8''{quote(safe_name)}",
        })
    return FileResponse(path=str(resolved), filename=safe_name, media_type="application/octet-stream",)
