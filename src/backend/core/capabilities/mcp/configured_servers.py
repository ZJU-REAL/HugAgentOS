"""The configured MCP servers: shared ones from a revision-checked cache, a user's own per read."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Dict, Optional

from core.capabilities.mcp.builtin_specs import is_removed_builtin_mcp_server
from core.capabilities.mcp.oauth import user_grants
from core.capabilities.mcp.server_config import server_config
from core.foundation.config.mcp_config import (
    builtin_available_on_this_plane,
    builtin_launcher_serves_this_plane,
    launcher_backed,
)
from core.foundation.db.engine import SessionLocal
from core.foundation.db.models import AdminMcpServer
from core.foundation.db.revisions import capability_revision
from core.foundation.harness.constants import MCP_CHANGED
from core.foundation.harness.registry.cache_invalidation import cache_invalidators
from core.foundation.harness.registry.device_catalog import local_plugin_configs

logger = logging.getLogger(__name__)

_CACHE_TTL = 30.0


class McpServerConfigService:
    """Reads MCP server configs from DB with in-memory revision-checked caching."""

    _instance: Optional[McpServerConfigService] = None
    _instance_lock = threading.Lock()

    def __init__(self) -> None:
        self._cache: Optional[Dict[str, dict]] = None
        self._cache_all: Optional[Dict[str, dict]] = None
        self._cache_ts: float = 0.0
        self._cache_rev: Optional[str] = None
        self._lock = threading.Lock()

    @classmethod
    def get_instance(cls) -> McpServerConfigService:
        if cls._instance is None:
            with cls._instance_lock:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance

    def get_all_servers(
        self, enabled_only: bool = True, *, use_cache: bool = True
    ) -> Dict[str, dict]:
        if not use_cache:
            with self._lock:
                return self._load_from_db(enabled_only, strict=True)
        if (time.monotonic() - self._cache_ts) < _CACHE_TTL and self._revision_current():
            # Read once: another thread may invalidate the cache at any point here.
            cached = self._cached(enabled_only)
            if cached is not None:
                return cached
        with self._lock:
            if (time.monotonic() - self._cache_ts) < _CACHE_TTL:
                cached = self._cached(enabled_only)
                if cached is not None:
                    return cached
            return self._load_from_db(enabled_only)

    def _cached(self, enabled_only: bool) -> Optional[Dict[str, dict]]:
        """A copy of the cached servers, or None when nothing is cached."""
        enabled, everything = self._cache, self._cache_all
        if enabled is None:
            return None
        return dict(enabled if enabled_only else everything or enabled)

    def _revision_current(self) -> bool:
        observed = capability_revision.current_revision()
        if observed is None:
            return True
        if observed != self._cache_rev:
            self._cache_ts = 0.0
            return False
        return True

    def _load_from_db(self, enabled_only: bool, *, strict: bool = False) -> Dict[str, dict]:
        enabled_map: Dict[str, dict] = {}
        all_map: Dict[str, dict] = {}
        revision: Optional[str] = None
        try:
            with SessionLocal() as session:
                revision = capability_revision.read_revision(session)
                rows = (
                    session.query(AdminMcpServer)
                    .filter(AdminMcpServer.owner_user_id.is_(None))
                    .order_by(AdminMcpServer.sort_order, AdminMcpServer.server_id)
                    .all()
                )
                launcher_here = builtin_launcher_serves_this_plane()
                for row in rows:
                    if not builtin_available_on_this_plane(
                        row.server_id
                    ) or is_removed_builtin_mcp_server(
                        row.server_id,
                        source_plugin=row.source_plugin,
                    ):
                        continue
                    cfg = server_config(row)
                    if not launcher_here and launcher_backed(cfg.get("url") or ""):
                        continue
                    all_map[row.server_id] = cfg
                    if row.is_enabled:
                        enabled_map[row.server_id] = cfg
        except Exception as exc:
            logger.warning("[mcp_service] Failed to load from DB: %s", exc)
            if strict:
                raise
            return self._cached(enabled_only) or {}

        self._cache, self._cache_all = enabled_map, all_map
        self._cache_ts, self._cache_rev = time.monotonic(), revision
        return dict(enabled_map) if enabled_only else dict(all_map)

    def get_owned_servers(
        self,
        user_id: str,
        enabled_only: bool = True,
        *,
        strict: bool = False,
    ) -> Dict[str, dict]:
        if not user_id:
            return {}
        owned: Dict[str, dict] = {}
        try:
            with SessionLocal() as session:
                q = session.query(AdminMcpServer).filter(AdminMcpServer.owner_user_id == user_id)
                if enabled_only:
                    q = q.filter(AdminMcpServer.is_enabled.is_(True))
                for row in q.order_by(AdminMcpServer.sort_order, AdminMcpServer.server_id).all():
                    owned[row.server_id] = server_config(row)
                user_grants.attach(session, user_id, owned)
        except Exception as exc:
            if strict:
                raise
            logger.warning("[mcp_service] Failed to load owned servers for %s: %s", user_id, exc)
        owned.update(local_plugin_configs(user_id, enabled_only=enabled_only))
        return owned

    def invalidate_cache(self) -> None:
        with self._lock:
            self._cache = self._cache_all = None
            self._cache_ts = 0.0


cache_invalidators().register(
    MCP_CHANGED,
    "mcp_server_configs",
    lambda: McpServerConfigService.get_instance().invalidate_cache(),
)


def mcp_owner(extra_config: Optional[Dict[str, Any]]) -> Optional[str]:
    owner = extra_config.get("managed_by") if isinstance(extra_config, dict) else None
    return str(owner) if owner else None


def mcp_owner_label(extra_config: Optional[Dict[str, Any]]) -> str:
    return str(
        (extra_config or {}).get("managed_label") or (extra_config or {}).get("managed_by") or ""
    )
