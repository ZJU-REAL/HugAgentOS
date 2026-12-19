"""Account-owned connector resolution and shared snapshot locking."""

from __future__ import annotations

import threading
import time
from typing import Dict, List, Tuple

from core.db.engine import SessionLocal
from features.desktop.constants import EFFECTIVE_CONFIG_TTL_S

# ── 用户有效能力解析（manifest 与网关共用，30s per-user 缓存） ──────────

_effective_cache: Dict[str, Tuple[float, List[str], List[str], Dict[str, dict]]] = {}
_effective_lock = threading.Lock()

def _ttl_put(cache: dict, key, entry: tuple, now: float) -> None:
    for stale in [k for k, v in cache.items() if (now - v[0]) >= EFFECTIVE_CONFIG_TTL_S]:
        del cache[stale]
    cache[key] = entry

def _user_capability_configs(user_id: str, *, use_cache: bool = True) -> Tuple[List[str], List[str], Dict[str, dict]]:
    uid = str(user_id)
    now = time.monotonic()
    if use_cache:
        with _effective_lock:
            hit = _effective_cache.get(uid)
            if hit and (now - hit[0]) < EFFECTIVE_CONFIG_TTL_S:
                return list(hit[1]), list(hit[2]), dict(hit[3])
    from core.capabilities.catalog.resolver import resolve_all_runtime_enabled
    from core.llm.factory.tools.mcp_config import effective_mcp_server_keys as _effective_mcp_server_keys
    from core.capabilities.mcp.service import McpServerConfigService
    svc = McpServerConfigService.get_instance()
    owned = svc.get_owned_servers(uid, enabled_only=False, strict=not use_cache)
    with SessionLocal() as db:
        _skills, _agents, mcps = resolve_all_runtime_enabled(db, uid)
    all_cfgs = dict(svc.get_all_servers(enabled_only=True, use_cache=use_cache))
    all_cfgs.update(owned)
    available = list(all_cfgs.keys())
    enabled = _effective_mcp_server_keys(None, None, enabled_mcp_ids=list(mcps or []), owned_servers=owned)
    with _effective_lock:
        _ttl_put(_effective_cache, uid, (now, list(available), list(enabled), dict(all_cfgs)), now)
    return available, enabled, all_cfgs
