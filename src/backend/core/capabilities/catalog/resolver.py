"""Unified capability resolution: static catalog + DB capabilities + per-user overrides."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from threading import Lock
from time import monotonic
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from core.capabilities.catalog.runtime import get_runtime_catalog

logger = logging.getLogger(__name__)
_CAPABILITY_CACHE_TTL = 30.0


def _extract_ids_from_context(context: Dict[str, Any], key: str) -> Optional[List[str]]:
    raw = context.get(key)
    return [str(item).strip() for item in raw if str(item).strip()] if isinstance(raw, list) else None


def enabled_skill_ids_from_context(context: Dict[str, Any]) -> Optional[List[str]]:
    return _extract_ids_from_context(context, "enabled_skills")


def enabled_mcp_ids_from_context(context: Dict[str, Any]) -> Optional[List[str]]:
    return _extract_ids_from_context(context, "enabled_mcps")


def enabled_kb_ids_from_context(context: Dict[str, Any]) -> Optional[List[str]]:
    return _extract_ids_from_context(context, "enabled_kbs")


def _merge_kind(base_items: list, user_overrides: list, *, market_unlock: bool = False) -> List[str]:
    from core.capabilities.catalog.overrides import market_installed

    base_map = {
        iid: bool(item.get("enabled", True))
        for item in base_items
        if isinstance(item, dict) and (iid := str(item.get("id", "")).strip())
    }
    enabled_map = dict(base_map)
    for item in user_overrides:
        if isinstance(item, dict) and (iid := str(item.get("id", "")).strip()) in enabled_map:
            if base_map.get(iid, True) or (market_unlock and market_installed(item)):
                enabled_map[iid] = bool(item.get("enabled", False))
    return sorted(k for k, v in enabled_map.items() if v)


def _owned_enabled_ids(db: Session, user_id: str, overrides: Dict[str, Any]) -> Tuple[List[str], List[str]]:
    from core.db.models import AdminMcpServer, AdminSkill
    from core.harness.registry.execution_catalog import local_plugin_configs as configs

    def _ov_map(key: str) -> Dict[str, bool]:
        return {
            str(o["id"]).strip(): bool(o.get("enabled", False))
            for o in (overrides.get(key) or [])
            if isinstance(o, dict) and str(o.get("id", "")).strip()
        }

    def _collect(model, id_col, label: str, *, dep_gated: bool = False) -> List[str]:
        ov = _ov_map(label)
        try:
            q = db.query(id_col, model.is_enabled).filter(model.owner_user_id == user_id)
            if dep_gated:
                q = q.filter(model.dep_status == "ready")
            rows = q.all()
        except Exception as exc:  # noqa: BLE001
            logger.warning("owned %s resolve failed user=%s: %s", label, user_id, exc)
            return []
        return [rid for raw_id, is_en in rows if (rid := str(raw_id or "").strip()) and ov.get(rid, bool(is_en))]

    owned_mcps = set(_collect(AdminMcpServer, AdminMcpServer.server_id, "mcps"))
    mcp_overrides = _ov_map("mcps")
    owned_mcps.update(sid for sid in configs(user_id) if mcp_overrides.get(sid, True))
    return _collect(AdminSkill, AdminSkill.skill_id, "skills", dep_gated=True), sorted(owned_mcps)


def resolve_explicit_runtime_capabilities(
    db: Session, user_id: str, *, skill_ids: Optional[List[str]] = None, mcp_ids: Optional[List[str]] = None,
) -> Tuple[List[str], List[str], List[str], List[str]]:
    clean = lambda raw: list(dict.fromkeys(str(i).strip() for i in (raw or []) if isinstance(i, str) and i.strip()))
    requested_skills, requested_mcps = clean(skill_ids), clean(mcp_ids)
    if not requested_skills and not requested_mcps:
        return [], [], [], []

    base_catalog = get_runtime_catalog(db, include_runtime_details=False)
    allowed_skill_ids = {str(i.get("id") or "").strip() for i in (base_catalog.get("skills") or []) if isinstance(i, dict)}
    allowed_mcp_ids = {str(i.get("id") or "").strip() for i in (base_catalog.get("mcp") or []) if isinstance(i, dict)}

    from core.db.models import AdminMcpServer, AdminSkill
    from core.harness.registry.execution_catalog import local_plugin_configs as configs
    from core.harness.registry.run_capabilities import has_run_capabilities

    if requested_skills:
        for sid, owner, dep_status in db.query(AdminSkill.skill_id, AdminSkill.owner_user_id, AdminSkill.dep_status).filter(
            AdminSkill.skill_id.in_(requested_skills)
        ).all():
            (allowed_skill_ids.add if (owner in (None, user_id) and dep_status == "ready") else allowed_skill_ids.discard)(sid)

    if requested_mcps:
        for mid, owner in db.query(AdminMcpServer.server_id, AdminMcpServer.owner_user_id).filter(
            AdminMcpServer.server_id.in_(requested_mcps)
        ).all():
            (allowed_mcp_ids.add if owner in (None, user_id) else allowed_mcp_ids.discard)(mid)

    allowed_mcp_ids.update(configs(user_id))
    if requested_mcps:
        from core.harness.registry.marketplace_catalog import marketplace_catalog

        allowed_mcp_ids.difference_update(marketplace_catalog().suspended_mcp_ids(db, requested_mcps))
    if has_run_capabilities():
        from core.harness.registry.run_capabilities import resolve_explicit_ids

        allowed_skill_ids, allowed_mcp_ids = resolve_explicit_ids(user_id, allowed_skill_ids, allowed_mcp_ids, requested_skills)

    return (
        [s for s in requested_skills if s in allowed_skill_ids],
        [m for m in requested_mcps if m in allowed_mcp_ids],
        [s for s in requested_skills if s not in allowed_skill_ids],
        [m for m in requested_mcps if m not in allowed_mcp_ids],
    )


def _apply_desktop_cloud_bridge(result, *, user_id=None):
    skills, agents, mcps = result
    try:
        from core.harness.registry.execution_catalog import apply_to_enabled_mcp_ids, apply_to_enabled_skill_ids

        bridged_mcps = apply_to_enabled_mcp_ids(list(mcps)) if mcps is not None else None
        bridged_skills = apply_to_enabled_skill_ids(list(skills)) if skills is not None else None
    except Exception:  # noqa: BLE001
        bridged_skills, _, bridged_mcps = result
    from core.harness.registry.run_capabilities import has_run_capabilities

    if has_run_capabilities() and bridged_skills is not None:
        from core.harness.registry.run_capabilities import filter_available_names

        bridged_skills = filter_available_names(bridged_skills, user_id=user_id)
    return (bridged_skills, agents, bridged_mcps)


def _merge_owned(global_ids: List[str], owned_ids: List[str], user_id: str) -> List[str]:
    if not owned_ids:
        return global_ids
    from core.capabilities.skills.installation import base_entry_name

    global_set = set(global_ids)
    extra = [cid for cid in owned_ids if base_entry_name(cid, user_id) not in global_set]
    return sorted(global_set | set(extra)) if extra else global_ids


def resolve_all_runtime_enabled(
    db: Session, user_id: str,
) -> Tuple[Optional[List[str]], Optional[List[str]], Optional[List[str]]]:
    now = monotonic()
    try:
        from core.capabilities.catalog.overrides import CatalogService
        from core.db.capability_revision import current_revision

        overrides = CatalogService(db).get_user_overrides(user_id)
        stamp = (current_revision(), overrides)
        with process_state().capability_cache_lock:
            cached = process_state().capability_cache.get(user_id)
        if cached is not None and now < cached[0] and cached[1] == stamp:
            return _apply_desktop_cloud_bridge(cached[2], user_id=user_id)

        base = get_runtime_catalog(db, include_runtime_details=False)
        skills = _merge_kind(base.get("skills") or [], overrides.get("skills", []))
        agents = _merge_kind(base.get("agents") or [], overrides.get("agents", []))
        mcps = _merge_kind(base.get("mcp") or [], overrides.get("mcps", []), market_unlock=True)
        owned_skills, owned_mcps = _owned_enabled_ids(db, user_id, overrides)
        result = (_merge_owned(skills, owned_skills, user_id), agents, _merge_owned(mcps, owned_mcps, user_id))
        with process_state().capability_cache_lock:
            process_state().capability_cache[user_id] = (now + _CAPABILITY_CACHE_TTL, stamp, result)
        return _apply_desktop_cloud_bridge(result, user_id=user_id)
    except Exception as exc:
        logger.warning("resolve_all_runtime_enabled failed: %s (user=%s)", exc, user_id)
        return None, None, None


def invalidate_capability_cache(user_id: Optional[str] = None) -> None:
    with process_state().capability_cache_lock:
        if user_id is None:
            process_state().capability_cache.clear()
        else:
            process_state().capability_cache.pop(user_id, None)


def invalidate_after_override(user_id: str) -> None:
    try:
        from prompts.prompt_runtime import invalidate_prompt_cache

        invalidate_prompt_cache()
    except Exception:  # noqa: BLE001
        pass
    invalidate_capability_cache(str(user_id))


@dataclass
class ResolverState:
    capability_cache_lock: object = field(default_factory=Lock)
    capability_cache: Dict[str, Tuple[float, tuple, Tuple[Optional[List[str]], Optional[List[str]], Optional[List[str]]]]] = field(default_factory=dict)


_STATE = ResolverState()


def process_state() -> ResolverState:
    return _STATE
