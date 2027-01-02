"""Catalog override business logic."""

from typing import Any, Dict, List, Optional, Tuple

from core.capabilities.constants import OVERRIDE_MARKET_INSTALLED
from core.foundation.db.models import CatalogOverride
from core.foundation.db.repository import AuditLogRepository, CatalogRepository
from core.foundation.infra.time import utc_now
from sqlalchemy.orm import Session


def market_installed(override: Optional[Dict[str, Any]]) -> bool:
    """Whether an override is a market install that is still switched on."""
    config = (override or {}).get("config") or {}
    return bool(
        override and override.get("enabled")
        and isinstance(config, dict) and config.get(OVERRIDE_MARKET_INSTALLED)
    )


class CatalogService:
    def __init__(self, db: Session):
        self.db = db
        self.repo = CatalogRepository(db)

    def get_user_overrides(self, user_id: str, kind: Optional[str] = None) -> Dict[str, Any]:
        """A user's catalog overrides, organized by kind."""
        result = {"skills": [], "agents": [], "mcps": []}
        for override in self.repo.list_overrides(user_id, kind):
            bucket = result.get(f"{override.kind}s")
            if bucket is not None:
                bucket.append({
                    "id": override.item_id,
                    "enabled": override.enabled,
                    "config": override.config_data,
                })
        return result

    def update_override(
        self,
        user_id: str,
        kind: str,
        item_id: str,
        enabled: bool,
        config: Optional[Dict] = None
    ) -> Dict[str, Any]:
        override = self.repo.upsert_override(user_id, kind, item_id, enabled, config)
        self._audit(user_id, kind, item_id, enabled, config)
        return {
            "kind": override.kind,
            "item_id": override.item_id,
            "enabled": override.enabled,
            "config": override.config_data
        }

    def update_overrides(self, user_id: str, items: List[Tuple[str, str]], enabled: bool) -> None:
        """Switch several ``(kind, id)`` items at once: all of them change, or none."""
        for kind, item_id in items:
            override = self.repo.get_override(user_id, kind, item_id)
            if override is None:
                self.db.add(CatalogOverride(
                    user_id=user_id, kind=kind, item_id=item_id, enabled=enabled, config_data={},
                ))
            else:
                override.enabled, override.updated_at = enabled, utc_now()
        self.db.commit()
        for kind, item_id in items:
            self._audit(user_id, kind, item_id, enabled, None)

    def _audit(self, user_id: str, kind: str, item_id: str, enabled: bool, config: Optional[Dict]) -> None:
        AuditLogRepository(self.db).create({
            "user_id": user_id,
            "action": f"catalog.{kind}.{'enabled' if enabled else 'disabled'}",
            "resource_type": f"catalog_{kind}",
            "resource_id": item_id,
            "details": {"enabled": enabled, "config": config},
            "status": "success"
        })
