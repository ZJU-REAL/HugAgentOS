"""Database persistence and seed migration for system configuration."""

from __future__ import annotations

import logging
from typing import Optional

from core.foundation.config import constants as config_constants
from core.foundation.db.engine import SessionLocal
from core.foundation.db.models import SystemConfig

logger = logging.getLogger(__name__)


class SystemConfigurationStore:
    def set(self, key: str, value: str | None, updated_by: str = "admin") -> None:
        """Update a config value in DB."""
        try:
            with SessionLocal() as db:
                row = db.query(SystemConfig).filter(SystemConfig.config_key == key).first()
                if row is None:
                    logger.warning("[SystemConfigService] key %s not found, skipping set", key)
                    return
                row.config_value = value
                row.updated_by = updated_by
                db.commit()
        except Exception as exc:
            logger.error("[SystemConfigService] set(%s) failed: %s", key, exc)
            raise

    def bulk_set(self, items: list[dict], updated_by: str = "admin") -> None:
        """Batch update; each item: {key, value}. Masked secrets ('****') are skipped so the
        frontend's masked representation never overwrites the real value."""
        try:
            with SessionLocal() as db:
                for item in items:
                    key = item.get("key", "").strip()
                    value = item.get("value")
                    if not key:
                        continue
                    row = db.query(SystemConfig).filter(SystemConfig.config_key == key).first()
                    if row is None:
                        continue
                    if row.is_secret and isinstance(value, str) and "****" in value:
                        continue
                    row.config_value = value if value != "" else None
                    row.updated_by = updated_by
                db.commit()
        except Exception as exc:
            logger.error("[SystemConfigService] bulk_set failed: %s", exc)
            raise

    def _ensure_seed_rows(self, db) -> list[SystemConfig]:
        """Insert any missing seed config rows (idempotent) and return every row."""
        rows_by_key = {row.config_key: row for row in db.query(SystemConfig).all()}
        inserted_keys: set[str] = set()

        for key, val, display, desc, group, secret in config_constants.SEED_CONFIGS:
            if key not in rows_by_key:
                row = SystemConfig(
                    config_key=key,
                    config_value=val,
                    display_name=display,
                    description=desc,
                    group_key=group,
                    is_secret=secret,
                )
                db.add(row)
                rows_by_key[key] = row
                inserted_keys.add(key)
        migrated = self._migrate_legacy_knowledge_config(rows_by_key, inserted_keys)
        if inserted_keys or migrated:
            db.commit()
            logger.info(
                "[SystemConfigService] Inserted %d missing seed row(s), migrated %d legacy KB value(s)",
                len(inserted_keys),
                migrated,
            )
            return db.query(SystemConfig).all()
        return list(rows_by_key.values())

    @staticmethod
    def _migrate_legacy_knowledge_config(
        rows_by_key: dict[str, SystemConfig],
        inserted_keys: set[str],
    ) -> int:
        """Move the old shared KB connection into one provider exactly once.

        The shared knowledge_base.url/api_key/allowed_dataset_ids rows cannot prove which
        backend they belonged to, and copying them into the currently selected provider can
        leak one provider's credentials to another. Treat them as Dify values and leave
        FastGPT/WeKnora empty until configured. inserted_keys is the one-time guard: once
        scoped rows exist, legacy edits never overwrite them.
        """
        migrated = 0
        for field in config_constants.PROVIDER_SCOPED_KNOWLEDGE_FIELDS:
            destination_key = f"knowledge_base.dify.{field}"
            if destination_key not in inserted_keys:
                continue
            destination = rows_by_key.get(destination_key)
            legacy = rows_by_key.get(f"knowledge_base.{field}")
            legacy_value = getattr(legacy, "config_value", None)
            if (
                destination is not None
                and not getattr(destination, "config_value", None)
                and legacy_value not in (None, "")
            ):
                destination.config_value = legacy_value
                migrated += 1
        return migrated

    def load(self):
        new_cache: dict[str, Optional[str]] = {}
        new_meta: dict[str, dict] = {}
        try:
            with SessionLocal() as db:
                for row in self._ensure_seed_rows(db):
                    new_cache[row.config_key] = row.config_value
                    new_meta[row.config_key] = {
                        "config_key": row.config_key,
                        "config_value": row.config_value,
                        "display_name": row.display_name,
                        "description": row.description,
                        "group_key": row.group_key,
                        "is_secret": row.is_secret,
                        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
                        "updated_by": row.updated_by,
                    }
        except Exception as exc:
            logger.warning("[SystemConfigService] DB load failed, keeping stale cache: %s", exc)
            raise

        return new_cache, new_meta
