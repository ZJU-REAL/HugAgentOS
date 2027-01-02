"""Publishing and hosted file retrieval of chat-built sites."""

from __future__ import annotations

import logging
import mimetypes
import os
import posixpath
import re
import shutil
import uuid
from typing import Any, Dict, List, Optional, Tuple

from core.foundation.infra.exceptions import BadRequestError
from core.foundation.infra.time import utc_now
from core.workspace.files.storage import get_storage
from features.sites.constants import MAX_SITE_FILE_BYTES, MAX_SITE_TOTAL_BYTES
from features.sites.edition import (
    resolve_site_scope,
    site_management_permission,
    site_scope_write_fields,
)
from features.sites.management import SiteManagementMixin
from features.sites.models import Site
from features.sites.repository import SiteRepository
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

logger = logging.getLogger(__name__)

MAX_SITES_PER_USER = 50
KEEP_VERSIONS = 3
RESERVED_PATH_PREFIX = "__api"
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,48}[a-z0-9]$")
RESERVED_SLUGS = {
    "api", "assets", "admin", "config", "docs", "files", "gateway", "health", "home",
    "login", "logout", "openapi", "redoc", "register", "share", "site", "sites", "static", "www",
}
_EXTRA_MIME = {
    ".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css", ".json": "application/json",
    ".svg": "image/svg+xml", ".wasm": "application/wasm", ".woff": "font/woff", ".woff2": "font/woff2",
    ".ttf": "font/ttf", ".ico": "image/x-icon", ".webp": "image/webp", ".md": "text/markdown",
    ".webmanifest": "application/manifest+json",
}
_TEXT_MIME_PREFIXES = ("text/",)
_TEXT_MIME_EXACT = {"application/json", "application/javascript", "image/svg+xml"}


def guess_site_mime(path: str) -> str:
    ext = posixpath.splitext(path)[1].lower()
    mime = _EXTRA_MIME.get(ext) or mimetypes.guess_type(path)[0] or "application/octet-stream"
    return f"{mime}; charset=utf-8" if (mime.startswith(_TEXT_MIME_PREFIXES) or mime in _TEXT_MIME_EXACT) else mime


def normalize_rel_path(path: str) -> Optional[str]:
    raw = (path or "").strip().lstrip("/")
    if not raw:
        return None
    norm = posixpath.normpath(raw)
    if norm.startswith(("../", "/")) or norm in ("..", ".") or "\\" in norm or any(ord(c) < 0x20 for c in norm):
        return None
    return norm


def site_publish_payload(site: Site, **extra: Any) -> Dict[str, Any]:
    return {
        "ok": True, "site_id": site.site_id, "slug": site.slug, "url": f"/site/{site.slug}/",
        "title": site.title, "visibility": site.visibility, "version": site.current_version,
        "file_count": site.file_count, "total_size_bytes": site.total_size_bytes, **extra,
    }


class SiteService(SiteManagementMixin):
    def __init__(self, db: Session):
        self.db = db
        self.repo = SiteRepository(db)

    @staticmethod
    def looks_like_source_tree(names) -> bool:
        names = set(names)
        return "package.json" in names and any(n.startswith(("src/", "vite.config.")) for n in names)

    def publish(
        self, *, user_id: str, files: List[Tuple[str, bytes]], title: str, slug: str = "", site_id: str = "",
        chat_id: Optional[str] = None, visibility: str = "public", description: str = "",
        scope_id: Optional[str] = None, project_id: Optional[str] = None, build_info: Optional[dict] = None,
    ) -> Site:
        title = (title or "").strip()
        if not title:
            raise BadRequestError("站点标题不能为空")
        resolved_scope_id = resolve_site_scope(self.db, user_id, visibility, scope_id) if not site_id else None
        cleaned = self._validate_files(files)
        entry_file = self._pick_entry_file(cleaned)

        if chat_id:
            from core.foundation.db.models import ChatSession
            if not self.db.query(ChatSession.chat_id).filter(ChatSession.chat_id == chat_id).first():
                chat_id = None

        if site_id:
            site = self.get_owned(site_id, user_id, required="edit", for_update=True)
            if project_id and site.project_id != project_id:
                raise BadRequestError("目标站点与当前源码项目不一致")
            if site_management_permission(self.db, site, user_id) != "admin":
                title = description = ""  # keeps the site's own
            return self._publish_new_version(
                site, user_id, cleaned, title=title, entry_file=entry_file,
                description=description, build_info=build_info,
            )

        if self.repo.count_by_user(user_id) >= MAX_SITES_PER_USER:
            raise BadRequestError(f"站点数量已达上限（{MAX_SITES_PER_USER} 个），请先删除不用的站点")
        if project_id:
            from core.foundation.auth.edition import resolve_project_permission
            from core.foundation.db.models import Project
            from fastapi import HTTPException
            project = self.db.get(Project, project_id)
            if project is None or resolve_project_permission(self.db, user_id, project) not in ("edit", "admin"):
                raise HTTPException(403, "无权在该项目发布站点")

        new_id, version = f"site_{uuid.uuid4().hex[:16]}", 1
        slug = self._resolve_slug(slug)  # before the files go up: a taken address must leave none behind
        self.db.commit()  # the upload can take seconds; hold no transaction meanwhile
        total_size = self._write_version_files(new_id, version, cleaned)
        try:
            return self.repo.create({
                "site_id": new_id, "slug": slug, "user_id": user_id, "chat_id": chat_id,
                **site_scope_write_fields(resolved_scope_id), "project_id": project_id or None,
                "title": title, "description": description or None, "visibility": visibility,
                "entry_file": entry_file, "current_version": version, "file_count": len(cleaned),
                "total_size_bytes": total_size,
                "extra_data": {
                    "versions": [self._version_meta(version, cleaned, total_size)],
                    **({"build": build_info} if build_info else {}),
                },
            })
        except Exception as exc:
            self.db.rollback()
            self._delete_version_files(new_id, version, cleaned)
            if isinstance(exc, IntegrityError) and self.repo.get_by_slug(slug):
                raise BadRequestError(f"slug '{slug}' 已被占用，请换一个") from exc
            raise

    def _publish_new_version(
        self, site: Site, user_id: str, cleaned: List[Tuple[str, bytes]], *, title: str, entry_file: str,
        description: str, build_info: Optional[dict] = None,
    ) -> Site:
        """Publish in three steps: take a version number under the row lock ``site`` was read with,
        upload without any lock, then switch the site over. Visitors never wait for the upload."""
        site_id, meta = site.site_id, dict(site.extra_data or {})
        texts = {key: value for key, value in (("title", title), ("description", description)) if value}
        version = 1 + max(
            int(site.current_version or 1), int(meta.get("last_version") or 0),
            *(int(v.get("version") or 0) for v in meta.get("versions") or []),
        )
        site.extra_data = {**meta, "last_version": version}
        flag_modified(site, "updated_at")  # taking a number is not an edit
        self.db.commit()
        total_size = self._write_version_files(site_id, version, cleaned)
        try:
            site = self.get_owned(site_id, user_id, required="edit", for_update=True)
            meta = dict(site.extra_data or {})
            published = list(meta.get("versions") or [])
            newest = all(int(v.get("version") or 0) < version for v in published)
            published.append(self._version_meta(version, cleaned, total_size))
            meta["versions"] = sorted(published, key=lambda v: int(v.get("version") or 0))[-20:]
            data: Dict[str, Any] = {"extra_data": meta}
            if newest:  # a publish that started later and finished first stays the live one
                if build_info:
                    meta["build"] = build_info
                data.update(
                    texts, entry_file=entry_file, current_version=version, file_count=len(cleaned),
                    total_size_bytes=total_size,
                )
            updated = self.repo.update(site_id, data)
        except Exception:
            self.db.rollback()
            self._delete_version_files(site_id, version, cleaned)
            raise
        self._prune_old_versions(site_id, version)
        return updated

    @staticmethod
    def _version_meta(version: int, cleaned: List[Tuple[str, bytes]], total_size: int) -> Dict[str, Any]:
        return {"version": version, "file_count": len(cleaned), "total_size_bytes": total_size, "created_at": utc_now().isoformat()}

    def _validate_files(self, files: List[Tuple[str, bytes]]) -> List[Tuple[str, bytes]]:
        if not files:
            raise BadRequestError("站点内容为空（目录里没有可发布的文件）")
        cleaned: List[Tuple[str, bytes]] = []
        seen, total = set(), 0
        for raw_path, content in files:
            norm = normalize_rel_path(raw_path)
            if norm is None:
                raise BadRequestError(f"非法文件路径：{raw_path}")
            if norm == RESERVED_PATH_PREFIX or norm.startswith(RESERVED_PATH_PREFIX + "/"):
                raise BadRequestError(f"路径前缀 {RESERVED_PATH_PREFIX}/ 是站点动态接口保留区，不能发布同名文件：{norm}")
            if norm in seen:
                continue
            if len(content) > MAX_SITE_FILE_BYTES:
                raise BadRequestError(f"单文件超限：{norm}（{len(content)} bytes > {MAX_SITE_FILE_BYTES}）")
            total += len(content)
            if total > MAX_SITE_TOTAL_BYTES:
                raise BadRequestError(f"站点总大小超限（> {MAX_SITE_TOTAL_BYTES // (1024 * 1024)}MB）")
            seen.add(norm)
            cleaned.append((norm, content))
        return cleaned

    @staticmethod
    def _pick_entry_file(cleaned: List[Tuple[str, bytes]]) -> str:
        paths = {p for p, _ in cleaned}
        if "index.html" in paths:
            return "index.html"
        root_htmls = sorted(p for p in paths if "/" not in p and p.endswith((".html", ".htm")))
        if len(root_htmls) == 1:
            return root_htmls[0]
        raise BadRequestError("站点根目录必须有 index.html（或唯一的一个 .html 文件作为入口）")

    def _resolve_slug(self, slug: str) -> str:
        slug = (slug or "").strip().lower()
        if slug:
            if not SLUG_RE.match(slug):
                raise BadRequestError("slug 仅支持 3-50 位小写字母/数字/连字符，且首尾为字母数字")
            if slug in RESERVED_SLUGS:
                raise BadRequestError(f"slug '{slug}' 是保留字，请换一个")
            if self.repo.get_by_slug(slug):
                raise BadRequestError(f"slug '{slug}' 已被占用，请换一个")
            return slug
        for _ in range(5):
            if not self.repo.get_by_slug(candidate := f"s-{uuid.uuid4().hex[:8]}"):
                return candidate
        raise BadRequestError("slug 生成失败，请重试")

    def _write_version_files(self, site_id: str, version: int, cleaned: List[Tuple[str, bytes]]) -> int:
        storage, total = get_storage(), 0
        try:
            for rel_path, content in cleaned:
                storage.upload_bytes(content, f"sites/{site_id}/v{version}/{rel_path}")
                total += len(content)
        except Exception:
            self._delete_version_files(site_id, version, cleaned)
            raise
        return total

    @staticmethod
    def _delete_version_files(site_id: str, version: int, cleaned: List[Tuple[str, bytes]]) -> None:
        """Take back the files of a version that never went live."""
        for rel_path, _ in cleaned:
            try:
                get_storage().delete(f"sites/{site_id}/v{version}/{rel_path}")
            except Exception as exc:  # noqa: BLE001
                logger.warning("site %s v%s 未发布文件清理失败: %s", site_id, version, exc)

    def _prune_old_versions(self, site_id: str, current_version: int) -> None:
        if os.getenv("STORAGE_TYPE", "local").lower() != "local":
            return
        site_dir = os.path.join(os.getenv("STORAGE_PATH", "./storage"), "sites", site_id)
        if not os.path.isdir(site_dir):
            return
        cutoff = current_version - KEEP_VERSIONS
        try:
            for name in os.listdir(site_dir):
                if name.startswith("v") and name[1:].isdigit() and int(name[1:]) <= cutoff:
                    shutil.rmtree(os.path.join(site_dir, name), ignore_errors=True)
        except OSError as exc:
            logger.warning("site %s 历史版本清理失败: %s", site_id, exc)

    @staticmethod
    def resolve_site_file(site: Site, path: str) -> Optional[Tuple[bytes, str]]:
        entry, raw = site.entry_file or "index.html", (path or "").strip()
        if not raw or raw == "/":
            candidates = [entry]
        else:
            norm = normalize_rel_path(raw)
            if norm is None:
                return None
            if raw.endswith("/"):
                candidates = [f"{norm}/index.html"]
            else:
                candidates = [norm] + ([f"{norm}/index.html", entry] if "." not in posixpath.basename(norm) else [])
        storage, prefix = get_storage(), f"sites/{site.site_id}/v{site.current_version}"
        for cand in candidates:
            try:
                return storage.download_bytes(f"{prefix}/{cand}"), guess_site_mime(cand)
            except Exception:
                continue
        return None
