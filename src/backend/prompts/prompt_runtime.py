"""Runtime hooks and caches for pluggable prompt assembly."""

from __future__ import annotations

import logging
import os
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from threading import Lock
from time import monotonic
from typing import Any, Dict, List, Optional, Tuple

from core.agent.prompt_pool import versions as prompt_versions_module
from core.foundation.harness.constants import MCP_CHANGED
from core.foundation.harness.execution_manifest import stable_hash
from core.foundation.harness.registry.cache_invalidation import cache_invalidators
from prompts.constants import PROJECT_MODE_DISPLAY_NAME, PROJECT_MODE_PART_ID
from prompts.provider import FilesystemPromptProvider

_PROMPT_CACHE_MAX_ENTRIES = 256
_prompt_cache_lock = Lock()
_prompt_cache: "OrderedDict[tuple, Tuple[float, str, Tuple[Dict[str, Any], ...]]]" = OrderedDict()

_db_version_cache_lock = Lock()
_db_version_cache: Optional[Tuple[float, str]] = None
_DB_VERSION_CACHE_TTL = 30.0

_db_parts_preloaded_lock = Lock()
_db_parts_preloaded: Optional[Dict[str, Dict[str, Any]]] = None

_BACKEND_ROOT = Path(__file__).resolve().parents[1]

_TOOLS_AND_SKILLS_NOTICE = (
    "## 工具与技能\n\n"
    "当前已为你注入若干 MCP 工具，每个工具的适用场景、与其他工具的取舍、"
    "关键参数都写在其 description 字段里——选工具时请认真阅读 description "
    "里的中文「何时使用 / 何时改用别的工具」段落。\n\n"
    "除 MCP 工具外，系统还提供 **Agent Skills**（技能），列在下方。"
    "处理请求时先匹配技能描述；没有匹配技能时，再直接调用最合适的 MCP 工具。"
)


def _prompt_cache_store(key: tuple, entry: Tuple[float, str, Tuple[Dict[str, Any], ...]]) -> None:
    with _prompt_cache_lock:
        now = monotonic()
        for stale in [k for k, (expires_at, _, _) in _prompt_cache.items() if expires_at <= now]:
            del _prompt_cache[stale]
        _prompt_cache[key] = entry
        _prompt_cache.move_to_end(key)
        while len(_prompt_cache) > _PROMPT_CACHE_MAX_ENTRIES:
            _prompt_cache.popitem(last=False)


def _get_db_prompt_version() -> str:
    global _db_version_cache
    now = monotonic()
    with _db_version_cache_lock:
        if _db_version_cache is not None and now < _db_version_cache[0]:
            return _db_version_cache[1]
    try:
        from core.foundation.db.engine import SessionLocal
        from core.foundation.db.models import AdminPromptPart
        from sqlalchemy import func

        with SessionLocal() as db:
            res = db.query(func.max(AdminPromptPart.updated_at)).scalar()
            val = res.isoformat() if res else ""
    except Exception:
        val = ""
    with _db_version_cache_lock:
        _db_version_cache = (now + _DB_VERSION_CACHE_TTL, val)
    return val


def _load_db_prompt_parts() -> Dict[str, Dict[str, Any]]:
    with _db_parts_preloaded_lock:
        if _db_parts_preloaded is not None:
            return _db_parts_preloaded
    return _fetch_db_prompt_parts()


def _fetch_db_prompt_parts() -> Dict[str, Dict[str, Any]]:
    try:
        from core.foundation.db.engine import SessionLocal
        from core.foundation.db.models import AdminPromptPart

        with SessionLocal() as db:
            rows = db.query(AdminPromptPart).order_by(AdminPromptPart.sort_order, AdminPromptPart.part_id).all()
            return {r.part_id: {"content": r.content, "sort_order": r.sort_order, "is_enabled": r.is_enabled} for r in rows}
    except Exception:
        return {}


def _env_bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    return default if v is None else v.strip().lower() in {"1", "true", "yes", "y", "on"}


def warmup_prompt_cache() -> None:
    global _db_parts_preloaded
    ensure_project_mode_part_seeded()
    parts = _fetch_db_prompt_parts()
    with _db_parts_preloaded_lock:
        _db_parts_preloaded = parts
    _get_db_prompt_version()
    logging.getLogger(__name__).info("[prompt_cache] Warmed up: %d DB prompt parts loaded", len(parts))


def invalidate_prompt_cache() -> None:
    global _db_parts_preloaded, _db_version_cache
    with _db_parts_preloaded_lock:
        _db_parts_preloaded = None
    with _db_version_cache_lock:
        _db_version_cache = None
    with _prompt_cache_lock:
        _prompt_cache.clear()
    parts = _fetch_db_prompt_parts()
    with _db_parts_preloaded_lock:
        _db_parts_preloaded = parts
    _get_db_prompt_version()
    logging.getLogger(__name__).info("[prompt_cache] Invalidated and re-warmed: %d DB prompt parts", len(parts))


cache_invalidators().register(MCP_CHANGED, "prompt_cache", invalidate_prompt_cache)


def build_subagent_system_prompt(
    user_agent: Any, tool_schemas: list, enabled_mcp_keys: list[str], kb_catalog_section: str = "",
) -> str:
    """Build system prompt for a subagent with day-granular date placed last for prefix cache hits."""
    now = datetime.now().strftime("%Y-%m-%d")
    fs = FilesystemPromptProvider(
        prompt_dir=_resolve_prompt_dir(os.getenv("PROMPT_DIR") or "./prompts/prompt_text/default"),
        strict_vars=False,
    )
    active_parts: Dict[str, str] = {}
    try:
        if av := prompt_versions_module.get_active_version("system"):
            active_parts = {
                (p.get("part_id") or "").strip(): p.get("content") or ""
                for p in (av.get("parts") or []) if p.get("is_enabled", True)
            }
    except Exception:
        pass

    def _load_segment(key: str) -> str:
        pid = f"system/{key}"
        return active_parts[pid] if pid in active_parts else fs.get_prompt(key, "system", vars={"now": now})

    segments: List[str] = []
    if custom := (user_agent.system_prompt or "").strip():
        segments.append(f"## 角色设定\n{custom}")
    for key in ("20_tools_policy", "65_citations", "60_format"):
        if text := _load_segment(key).strip():
            segments.append(text)
    if tool_schemas:
        segments.append(_TOOLS_AND_SKILLS_NOTICE)
    if kb_catalog_section:
        segments.append(kb_catalog_section)
    segments.append(f"## 当前时间\n{now}")
    return "\n\n".join(segments)


def _resolve_prompt_dir(config_prompt_dir: str) -> Path:
    path = Path(os.getenv("PROMPT_DIR") or config_prompt_dir)
    if path.is_absolute():
        return path
    cwd_path = Path.cwd() / path
    if cwd_path.exists():
        return cwd_path
    backend_path = _BACKEND_ROOT / path
    return backend_path if backend_path.exists() else cwd_path


def _extract_tool_names(tools) -> Tuple[str, ...]:
    names = []
    for tool in tools or []:
        name = getattr(tool, "name", None)
        if not name and isinstance(tool, dict):
            func_info = tool.get("function", {})
            name = func_info.get("name") if isinstance(func_info, dict) else None
        if name:
            names.append(name)
    return tuple(sorted(names))


def _prompt_cache_context_hash(ctx: Dict[str, Any]) -> str:
    payload: Dict[str, Any] = {}
    for key, value in ctx.items():
        if key == "now":
            continue
        if key == "tools":
            payload[key] = [
                tool if isinstance(tool, dict) else {
                    "name": getattr(tool, "name", ""),
                    "description": getattr(tool, "description", ""),
                    "parameters": getattr(tool, "parameters", None) or getattr(tool, "input_schema", None) or {},
                }
                for tool in (value or [])
            ]
        else:
            payload[key] = value
    return stable_hash(payload)


from prompts.project_section import _PROJECT_MODE_DEFAULT_TEMPLATE  # noqa: E402


def ensure_project_mode_part_seeded() -> None:
    """Idempotently seed the project_mode part into the active 'system' version at startup."""
    log = logging.getLogger(__name__)
    try:
        try:
            prompt_versions_module.seed_from_filesystem()
        except Exception:
            pass
        active = prompt_versions_module.get_active_version("system")
        if not active or not active.get("id"):
            log.warning("[prompt_seed] no active system version; skipped project_mode seed")
            return
        added: List[bool] = []

        def add_project_mode(parts: List[Dict[str, Any]]) -> Optional[List[Dict[str, Any]]]:
            if any((p.get("part_id") or "").strip() == PROJECT_MODE_PART_ID for p in parts):
                return None
            max_order = max((int(p.get("sort_order") or 0) for p in parts), default=0)
            added.append(True)
            return parts + [{
                "part_id": PROJECT_MODE_PART_ID, "content": _PROJECT_MODE_DEFAULT_TEMPLATE,
                "display_name": PROJECT_MODE_DISPLAY_NAME,
                "sort_order": max(max_order + 100, 9000), "is_enabled": True,
            }]

        prompt_versions_module.mutate_version_parts("system", active["id"], add_project_mode, updated_by="system_seed")
        if added:
            log.info("[prompt_seed] seeded %s into active system version=%s", PROJECT_MODE_PART_ID, active["id"])
    except Exception as exc:  # noqa: BLE001
        log.warning("[prompt_seed] ensure_project_mode_part_seeded skipped: %s", exc)


from prompts.system_builder import build_system_prompt  # noqa: E402, F401
