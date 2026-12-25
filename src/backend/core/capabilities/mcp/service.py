"""MCP server configuration service (DB-driven, revision-aware TTL cache)."""

from __future__ import annotations

import functools
import json
import logging
import os
import threading
import time
from typing import Any, Dict, List, Optional, Set
from urllib.parse import urlparse, urlunparse

from core.capabilities.mcp.builtin_specs import BUILTIN_MCP_SERVERS
from core.capabilities.mcp.edition import edition_retired_builtin_mcp_server_ids
from core.db.engine import SessionLocal
from core.db.models import AdminMcpServer

logger = logging.getLogger(__name__)

_CACHE_TTL = 30.0
RETIRED_BUILTIN_MCP_SERVER_IDS: Set[str] = {
    "report_export_mcp", "generate_chart_tool", "query_database",
    *edition_retired_builtin_mcp_server_ids(),
}


def rewrite_builtin_mcp_host(url: str) -> str:
    """Point built-in http://mcp:<port>/mcp URLs at settings.server.mcp_host and local port namespace."""
    if not url or ("//mcp:" not in url and "//mcp/" not in url):
        return url
    from core.config.settings import settings

    try:
        parts = urlparse(url)
        if parts.hostname != "mcp":
            return url
        host, port = settings.server.mcp_host, parts.port
        if port:
            from extensions.mcp_servers._ports import PORTS, _BASE_PORTS

            port = {base: PORTS[sid] for sid, base in _BASE_PORTS.items()}.get(port, port)
        netloc = f"{host}:{port}" if port else host
        path = "/mcp" if parts.path == "/mcp/" else parts.path
        return urlunparse(parts._replace(netloc=netloc, path=path))
    except Exception:
        return url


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

    def get_all_servers(self, enabled_only: bool = True, *, use_cache: bool = True) -> Dict[str, dict]:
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
        from core.db.capability_revision import current_revision

        observed = current_revision()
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
                from core.config.mcp_config import (
                    builtin_available_on_this_plane, builtin_launcher_serves_this_plane, launcher_backed,
                )
                from core.db.capability_revision import read_revision

                revision = read_revision(session)
                rows = (
                    session.query(AdminMcpServer)
                    .filter(AdminMcpServer.owner_user_id.is_(None))
                    .order_by(AdminMcpServer.sort_order, AdminMcpServer.server_id)
                    .all()
                )
                launcher_here = builtin_launcher_serves_this_plane()
                for row in rows:
                    if not builtin_available_on_this_plane(row.server_id) or is_removed_builtin_mcp_server(
                        row.server_id, source_plugin=row.source_plugin,
                    ):
                        continue
                    cfg = self._row_to_config(row)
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

    def _row_to_config(self, row: AdminMcpServer) -> dict:
        cfg: Dict[str, Any] = {
            "transport": row.transport,
            "source_plugin": row.source_plugin,
            "owner_user_id": row.owner_user_id,
            "display_name": row.display_name or row.server_id,
            "description": row.description or "",
        }
        if row.transport == "stdio":
            cfg["command"] = row.command or "python"
            cfg["args"] = list(row.args or [])

        plaintext_headers: Dict[str, str] = {}
        if row.headers:
            from core.capabilities.mcp.management import decrypt_mcp_headers

            plaintext_headers = decrypt_mcp_headers(row.headers)

        if row.transport in ("streamable_http", "sse"):
            from core.capabilities.mcp.management import materialize_mcp_http_connection, mcp_oauth_bundle_storage_key

            runtime_url, runtime_headers = materialize_mcp_http_connection(row.url or "", plaintext_headers)
            cfg["url"] = rewrite_builtin_mcp_host(runtime_url)
            if runtime_headers:
                cfg["headers"] = runtime_headers
            if oauth_raw := plaintext_headers.get(mcp_oauth_bundle_storage_key()):
                try:
                    from core.capabilities.mcp.oauth_storage import OAuthBundleStorage, build_oauth_provider

                    oauth_bundle = json.loads(oauth_raw)
                    cfg["oauth_provider"] = build_oauth_provider(
                        cfg["url"], oauth_bundle, storage=OAuthBundleStorage(oauth_bundle, server_id=row.server_id),
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Invalid OAuth bundle for MCP '%s': %s", row.server_id, exc)

        if env := self._build_env(row):
            cfg["env"] = env

        extra = row.extra_config if isinstance(row.extra_config, dict) else {}
        for key in ("market_item", "credential_source"):
            if extra.get(key):
                cfg[key] = extra[key]
        for key in ("execution_timeout", "transport_timeout", "permission_default"):
            if extra.get(key) is not None:
                cfg[key] = extra[key]
        if isinstance(extra.get("tool_permissions"), dict):
            cfg["tool_permissions"] = dict(extra["tool_permissions"])
        return cfg

    def _build_env(self, row: AdminMcpServer) -> Dict[str, str]:
        env: Dict[str, str] = {k: v for k in (row.env_inherit or []) if (v := os.getenv(k)) is not None}
        env.update({k: v for k, v in (row.env_vars or {}).items() if isinstance(v, str)})
        for loader in (
            lambda: __import__("core.models.config", fromlist=["ModelConfigService"]).ModelConfigService.get_instance().get_mcp_env_overlay(),
            lambda: __import__("core.config.store.system_config", fromlist=["SystemConfigService"]).SystemConfigService.get_instance().get_service_env_overlay(),
        ):
            try:
                if overlay := loader():
                    env.update(overlay)
            except Exception as fallback_error:
                from core.infra.failures import record_best_effort_failure
                record_best_effort_failure("core.capabilities.mcp.service:_build_env", fallback_error)
        return env

    def get_owned_servers(
        self, user_id: str, enabled_only: bool = True, *, strict: bool = False,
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
                    owned[row.server_id] = self._row_to_config(row)
                from core.capabilities.mcp import user_grants

                user_grants.attach(session, user_id, owned, self._row_to_config)
        except Exception as exc:
            if strict:
                raise
            logger.warning("[mcp_service] Failed to load owned servers for %s: %s", user_id, exc)
        from core.harness.registry.execution_catalog import local_plugin_configs

        owned.update(local_plugin_configs(user_id, enabled_only=enabled_only))
        return owned

    def invalidate_cache(self) -> None:
        with self._lock:
            self._cache = self._cache_all = None
            self._cache_ts = 0.0


def mcp_owner(extra_config: Optional[Dict[str, Any]]) -> Optional[str]:
    owner = extra_config.get("managed_by") if isinstance(extra_config, dict) else None
    return str(owner) if owner else None


def mcp_owner_label(extra_config: Optional[Dict[str, Any]]) -> str:
    return str((extra_config or {}).get("managed_label") or (extra_config or {}).get("managed_by") or "")


def is_removed_builtin_mcp_server(server_id: str, *, source_plugin: Optional[str] = None) -> bool:
    if source_plugin is not None:
        return False
    return server_id in RETIRED_BUILTIN_MCP_SERVER_IDS or server_id in _edition_absent_builtin_ids()


@functools.lru_cache(maxsize=1)
def _edition_absent_builtin_ids() -> frozenset[str]:
    from extensions.mcp_servers._ports import PORTS

    return frozenset(str(spec["server_id"]) for spec in BUILTIN_MCP_SERVERS if str(spec["server_id"]) not in PORTS)


def prune_removed_builtin_mcp_servers(db) -> List[str]:
    from core.capabilities.skills.store import write as skill_store
    from core.db.retire_chart_mcp import retire_chart_mcp

    rebound_skills: set[str] = set()
    if retire_chart_mcp(db.connection(), skill_ids=rebound_skills):
        skill_store.rewritten(db, rebound_skills)
        db.commit()
        McpServerConfigService.get_instance().invalidate_cache()

    removed_ids = RETIRED_BUILTIN_MCP_SERVER_IDS | _edition_absent_builtin_ids()
    rows = db.query(AdminMcpServer).filter(
        AdminMcpServer.server_id.in_(removed_ids),
        AdminMcpServer.owner_user_id.is_(None),
        AdminMcpServer.source_plugin.is_(None),
    ).all()
    pruned = sorted(row.server_id for row in rows)
    if not pruned:
        return []
    for row in rows:
        db.delete(row)
    db.commit()
    McpServerConfigService.get_instance().invalidate_cache()
    return pruned


def seed_builtin_mcp_servers_if_empty(db) -> List[str]:
    from core.config.mcp_config import mcp_http_url
    from extensions.mcp_servers._ports import PORTS

    if db.query(AdminMcpServer.server_id).filter(
        AdminMcpServer.owner_user_id.is_(None), AdminMcpServer.source_plugin.is_(None),
    ).first() is not None:
        return []
    seeded: List[str] = []
    for spec in BUILTIN_MCP_SERVERS:
        sid = spec["server_id"]
        if PORTS.get(sid) is None:
            continue
        db.add(AdminMcpServer(
            server_id=sid, display_name=spec["display_name"],
            description=spec.get("description", ""), user_intro=spec.get("user_intro"),
            transport="streamable_http", url=mcp_http_url(sid),
            is_enabled=spec.get("is_enabled", True), sort_order=spec.get("sort_order", 0),
            icon=spec.get("icon"),
        ))
        seeded.append(sid)
    if seeded:
        db.commit()
    return seeded
