"""Site management and access operations."""

from __future__ import annotations

import os
import shutil
from typing import Any, Dict, List, Optional, Tuple

from core.foundation.db.paging import apply_page
from core.foundation.infra.exceptions import BadRequestError, ResourceNotFoundError
from core.foundation.infra.time import utc_now
from core.workspace.files.storage import get_storage
from features.sites.edition import (
    can_view_site,
    resolve_site_scope,
    site_listing_predicate,
    site_management_permission,
    site_scope_write_fields,
)
from features.sites.models import Site
from features.sites.password import hash_access_password, verify_access_token

_PERM_RANK = {"view": 1, "edit": 2, "admin": 3}


class SiteManagementMixin:
    def list_sites(self, user_id: str, page: int = 1, page_size: int = 50) -> Tuple[List[Site], int]:
        query = self.db.query(Site).filter(Site.deleted_at.is_(None), site_listing_predicate(user_id))
        return apply_page(query.order_by(Site.updated_at.desc()), page=page, page_size=page_size).all(), query.count()

    def get_owned(self, site_id: str, user_id: str, *, required: str = "admin", for_update: bool = False) -> Site:
        from fastapi import HTTPException

        site = (
            self.db.query(Site).filter(Site.site_id == site_id, Site.deleted_at.is_(None)).populate_existing().with_for_update().first()
            if for_update else self.repo.get_by_id(site_id)
        )
        level = site_management_permission(self.db, site, user_id) if site else "none"
        if level == "none":
            raise ResourceNotFoundError("site", site_id)
        if _PERM_RANK[level] < _PERM_RANK[required]:
            raise HTTPException(403, "当前站点权限不足")
        return site

    def update_site(
        self, site_id: str, user_id: str, *, title: Optional[str] = None, visibility: Optional[str] = None,
        slug: Optional[str] = None, description: Optional[str] = None, scope_id: Optional[str] = None,
    ) -> Site:
        site = self.get_owned(site_id, user_id, for_update=True)
        data: Dict[str, Any] = {}
        if title is not None:
            title = title.strip()
            if not title:
                raise BadRequestError("站点标题不能为空")
            data["title"] = title
        if visibility is not None:
            resolved_scope_id = resolve_site_scope(self.db, user_id, visibility, scope_id)
            data["visibility"] = visibility
            data.update(site_scope_write_fields(resolved_scope_id))
        if description is not None:
            data["description"] = description or None
        if slug is not None and slug != site.slug:
            data["slug"] = self._resolve_slug(slug)
        return self.repo.update(site_id, data) if data else site

    def rollback(self, site_id: str, user_id: str, version: int) -> Site:
        site = self.get_owned(site_id, user_id, for_update=True)
        version = int(version)
        if version == site.current_version:
            raise BadRequestError(f"v{version} 已是当前线上版本")
        if version not in {int(v.get("version") or 0) for v in (site.extra_data or {}).get("versions") or []}:
            raise BadRequestError(f"版本 v{version} 不存在")
        try:
            get_storage().download_bytes(f"sites/{site.site_id}/v{version}/{site.entry_file or 'index.html'}")
        except Exception:
            raise BadRequestError(f"版本 v{version} 的文件已被清理，无法回滚")
        meta = dict(site.extra_data or {})
        meta["last_rollback"] = {"from": site.current_version, "to": version, "at": utc_now().isoformat()}
        return self.repo.update(site.site_id, {"current_version": version, "extra_data": meta})

    def set_access_password(self, site_id: str, user_id: str, password: str) -> Site:
        password_hash = hash_access_password(password)
        site = self.get_owned(site_id, user_id, for_update=True)
        return self.repo.update(site.site_id, {"access_password_hash": password_hash})

    def clear_access_password(self, site_id: str, user_id: str) -> Site:
        site = self.get_owned(site_id, user_id, for_update=True)
        return self.repo.update(site.site_id, {"access_password_hash": None})

    def authorize_access(self, site: Site, viewer_user_id: Optional[str], access_token: Optional[str]) -> bool:
        if not site.access_password_hash or verify_access_token(site, access_token):
            return True
        return bool(viewer_user_id and site_management_permission(self.db, site, viewer_user_id) != "none")

    def authorize_view(self, site: Site, viewer_user_id: Optional[str]) -> bool:
        return can_view_site(self.db, site, viewer_user_id)

    def delete_site(self, site_id: str, user_id: str) -> None:
        site = self.get_owned(site_id, user_id, for_update=True)
        self.repo.soft_delete(site.site_id)
        if os.getenv("STORAGE_TYPE", "local").lower() == "local":
            shutil.rmtree(os.path.join(os.getenv("STORAGE_PATH", "./storage"), "sites", site.site_id), ignore_errors=True)
