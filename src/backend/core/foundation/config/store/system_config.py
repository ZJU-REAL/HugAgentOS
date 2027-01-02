"""Thread-safe service that resolves service configs from the database with env fallback."""
from __future__ import annotations
import os
import threading
import time
from typing import Any, Optional
import logging
from core.foundation.config.constants import CACHE_TTL_SECONDS, CONFIG_KEY_TO_ENV, SWITCH_OFF_VALUES

logger = logging.getLogger(__name__)

# Loads and saves the rows; ``core.foundation.db`` is above this package, so the application registers it.
_registered: dict[str, Any] = {}


def register_system_configuration_store(store: Any) -> None:
    _registered["store"] = store


def system_configuration_store() -> Any:
    store = _registered.get("store")
    if store is None:
        raise RuntimeError("System configuration persistence is not registered")
    return store


# Half-way through its life the cache is reloaded on a thread of its own. Values are still never
# older than ``CACHE_TTL_SECONDS``, but under steady traffic no caller waits for the reload; many
# callers are coroutines, where that wait would stall every other request of the process.
_REFRESH_AHEAD_SECONDS = CACHE_TTL_SECONDS / 2


class SystemConfigService:
    """Thread-safe singleton that resolves service configs from DB with env fallback."""

    _instance: Optional["SystemConfigService"] = None
    _lock = threading.Lock()

    def __init__(self) -> None:
        self._cache: dict[str, Optional[str]] = {}
        self._cache_meta: dict[str, dict] = {}  # full row metadata
        self._cache_ts: float = 0.0
        self._cache_lock = threading.Lock()
        self._refreshing = False

    @classmethod
    def get_instance(cls) -> "SystemConfigService":
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance

    # ── get ─────────────────────────────────────────────

    def get(self, key: str, default: str | None = None) -> str | None:
        """Get a config value. DB first, then env fallback, then default."""
        self._maybe_refresh()
        value = self._cache.get(key)
        if value is not None:
            return value
        # env fallback
        env_key = CONFIG_KEY_TO_ENV.get(key)
        if env_key:
            env_val = os.getenv(env_key)
            if env_val is not None:
                return env_val.strip()
        return default

    def is_on(self, key: str) -> bool:
        """A default-on switch: off only when an administrator stored an off value."""
        return str(self.get(key) or "").strip().lower() not in SWITCH_OFF_VALUES

    def get_all_configs(self) -> list[dict]:
        """Return all config rows as dicts (for API responses)."""
        self._maybe_refresh()
        return list(self._cache_meta.values())

    def get_group_configs(self, group_key: str) -> list[dict]:
        """Return config rows for a specific group."""
        self._maybe_refresh()
        return [m for m in self._cache_meta.values() if m.get("group_key") == group_key]

    # ── set ─────────────────────────────────────────────────────────

    def set(self, key: str, value: str | None, updated_by: str = "admin") -> None:
        system_configuration_store().set(key, value, updated_by)
        self.invalidate_cache()

    def bulk_set(self, items: list[dict], updated_by: str = "admin") -> None:
        system_configuration_store().bulk_set(items, updated_by)
        self.invalidate_cache()

    # ── cache management ──────────────────────────────────────────

    def invalidate_cache(self) -> None:
        with self._cache_lock:
            # New dicts: a reader holding the old ones finishes with a consistent snapshot.
            self._cache = {}
            self._cache_meta = {}
            self._cache_ts = 0.0

    def _maybe_refresh(self) -> None:
        now = time.monotonic()
        age = now - self._cache_ts
        if age < CACHE_TTL_SECONDS and self._cache_meta:
            if age >= _REFRESH_AHEAD_SECONDS and not self._refreshing:
                self._refreshing = True
                threading.Thread(
                    target=self._refresh_ahead, name="system-config-refresh", daemon=True
                ).start()
            return
        with self._cache_lock:
            if now - self._cache_ts < CACHE_TTL_SECONDS and self._cache_meta:
                return
            self._load_from_db()
            self._cache_ts = time.monotonic()

    def _refresh_ahead(self) -> None:
        try:
            with self._cache_lock:
                # Invalidated or reloaded since: the next read, or that reload, has newer values.
                if self._cache_meta and time.monotonic() - self._cache_ts >= _REFRESH_AHEAD_SECONDS:
                    if self._load_from_db():
                        self._cache_ts = time.monotonic()
        finally:
            self._refreshing = False

    def _load_from_db(self) -> bool:
        try:
            values, metadata = system_configuration_store().load()
        except Exception as exc:
            logger.warning("[SystemConfigService] DB load failed, keeping stale cache: %s", type(exc).__name__)
            return False
        self._cache = values
        self._cache_meta = metadata
        return True

    # ── env overlay for MCP sub-processes ─────────────────────────

    def get_service_env_overlay(self) -> dict[str, str]:
        """Env vars for MCP sub-processes: every mapped config that has a value (DB or env fallback)."""
        overlay: dict[str, str] = {}
        for config_key, env_key in CONFIG_KEY_TO_ENV.items():
            val = self.get(config_key)
            if val is not None:
                overlay[env_key] = val
        return overlay
