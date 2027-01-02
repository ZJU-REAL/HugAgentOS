"""Content block read API routes (v1) — CE 子集（split：§5.2）.

社区版只保留前台读取端点：内容块读取、版本轮询、操作手册元信息。
内容写入 / 快照导入导出 / 资产上传属商业版内容台（ADMIN/CONFIG 令牌），
不在社区版提供——对应实现物理不进 CE 树。
"""
from datetime import timezone

from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from core.workspace.site_content.constants import DEFAULT_APP_CONFIG
from core.workspace.site_content.constants import DOCS_BLOCK_MAP
from core.workspace.site_content.branding import normalize_app_config
from core.foundation.db.engine import get_db
from core.foundation.db.models import ContentBlock
from core.foundation.infra.responses import success_response

router = APIRouter(prefix="/v1/content", tags=["Content"])


@router.get("/docs", summary="获取文档内容块（前台读取）")
def get_docs_content(db: Session = Depends(get_db)):
    """前台读取全部可编辑内容块：功能更新时间轴、能力中心、提示词广场、页面配置与应用配置，
    并附各块最近更新时间。无需鉴权，DB 缺失时对应字段返回空值。"""
    updates_row = db.query(ContentBlock).filter(ContentBlock.id == "docs_updates").first()
    caps_row = db.query(ContentBlock).filter(ContentBlock.id == "docs_capabilities").first()
    prompt_hub_row = db.query(ContentBlock).filter(ContentBlock.id == "prompt_hub").first()
    page_config_row = db.query(ContentBlock).filter(ContentBlock.id == "page_config").first()
    app_config_row = db.query(ContentBlock).filter(ContentBlock.id == "app_config").first()

    return success_response(data={
        "updates": updates_row.payload if updates_row else [],
        "capabilities": caps_row.payload if caps_row else [],
        "prompt_hub": prompt_hub_row.payload if prompt_hub_row else [],
        "page_config": page_config_row.payload if page_config_row else {},
        "app_config": normalize_app_config(app_config_row.payload if app_config_row else DEFAULT_APP_CONFIG),
        "updates_updated_at": updates_row.updated_at.isoformat() if updates_row and updates_row.updated_at else None,
        "capabilities_updated_at": caps_row.updated_at.isoformat() if caps_row and caps_row.updated_at else None,
        "page_config_updated_at": page_config_row.updated_at.isoformat() if page_config_row and page_config_row.updated_at else None,
        "app_config_updated_at": app_config_row.updated_at.isoformat() if app_config_row and app_config_row.updated_at else None,
    })


@router.get("/docs/version", summary="获取各内容块最新更新时间（轻量轮询）")
def get_docs_versions(db: Session = Depends(get_db)):
    """轻量轮询接口：仅返回各内容块的最新更新时间，供前端判断是否需要重新拉取正文。"""
    updated = dict(
        db.query(ContentBlock.id, ContentBlock.updated_at)
        .filter(ContentBlock.id.in_(list(DOCS_BLOCK_MAP.values())))
        .all()
    )
    versions = {
        alias: updated[db_id].isoformat() if updated.get(db_id) else None
        for alias, db_id in DOCS_BLOCK_MAP.items()
    }
    return success_response(data=versions)


# ── Manual (操作手册) ─────────────────────────────────────────────────────────

MANUAL_DIR = Path("/app/storage/manual")
# ASCII 文件名 — 中文名经过 docker save → tar → docker load 易被破坏，nginx 静态托管会 404。
MANUAL_FILENAME = "manual.pdf"


@router.get("/manual", summary="获取操作手册信息")
async def get_manual_info():
    """获取已上传操作手册 PDF 的元信息（是否存在、文件名、大小、上传时间、访问 URL）。无需鉴权。"""
    filepath = MANUAL_DIR / MANUAL_FILENAME
    if not filepath.exists():
        return success_response(data={"exists": False})

    stat = filepath.stat()
    return success_response(data={
        "exists": True,
        "filename": MANUAL_FILENAME,
        "size": stat.st_size,
        "uploaded_at": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
        "url": f"/docs/manual/{MANUAL_FILENAME}",
    })
