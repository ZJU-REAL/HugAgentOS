"""Site hosting table access."""

from typing import Any, Dict, Optional

from features.sites.models import Site
from core.foundation.infra.time import utc_now
from sqlalchemy import text
from sqlalchemy.orm import Session

_VIEW_LOCK_TIMEOUT_MS = 1000


class SiteRepository:
    def __init__(self, db: Session):
        self.db = db

    def get_by_id(self, site_id: str) -> Optional[Site]:
        return self.db.query(Site).filter(Site.site_id == site_id, Site.deleted_at.is_(None)).first()

    def get_by_slug(self, slug: str) -> Optional[Site]:
        return self.db.query(Site).filter(Site.slug == slug, Site.deleted_at.is_(None)).first()

    def count_by_user(self, user_id: str) -> int:
        return self.db.query(Site).filter(Site.user_id == user_id, Site.deleted_at.is_(None)).count()

    def create(self, data: Dict[str, Any]) -> Site:
        item = Site(**data)
        self.db.add(item)
        self.db.commit()
        self.db.refresh(item)
        return item

    def update(self, site_id: str, data: Dict[str, Any]) -> Optional[Site]:
        item = self.get_by_id(site_id)
        if not item:
            return None
        for key, value in data.items():
            setattr(item, key, value)
        item.updated_at = utc_now()
        self.db.commit()
        self.db.refresh(item)
        return item

    def soft_delete(self, site_id: str) -> bool:
        """Soft-delete; rewriting the slug lets the original address be reused."""
        item = self.get_by_id(site_id)
        if not item:
            return False
        ts = utc_now().strftime("%Y%m%d%H%M%S")
        item.slug = f"{item.slug}--del-{ts}"[:80]
        item.deleted_at = utc_now()
        self.db.commit()
        return True

    def increment_view(self, site_id: str) -> None:
        """Atomic +1 (no refresh, to avoid an extra query on the hosting hot path).

        A visit is not an edit: ``updated_at`` orders the owner's site list, so it is
        pinned here instead of taking the column's onupdate. Counting never waits long for a
        publish or an edit of the same site: losing one view is cheaper than a stuck worker.
        """
        if self.db.get_bind().dialect.name == "postgresql":
            self.db.execute(text(f"SET LOCAL lock_timeout = {_VIEW_LOCK_TIMEOUT_MS}"))
        self.db.query(Site).filter(Site.site_id == site_id).update(
            {Site.view_count: Site.view_count + 1, Site.updated_at: Site.updated_at}, synchronize_session=False
        )
        self.db.commit()
