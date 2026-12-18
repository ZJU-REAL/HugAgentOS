"""Unified capability resolution logic.

Centralises the merging of catalog.json defaults, public DB capabilities,
and per-user DB overrides so that every consumer (chat endpoint, factory,
workflow, subagents) uses the same algorithm.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from threading import Lock
from time import monotonic
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from core.capabilities.catalog.runtime import get_runtime_catalog

logger = logging.getLogger(__name__)

# ── Per-user capability cache ────────────────────────────────────────────
_CAPABILITY_CACHE_TTL = 30.0  # seconds

# user_id -> (expires_at, (capability revision, user overrides), (skills, agents, mcps))


# ── Context helpers (extract typed lists from a runtime context dict) ────────


def _extract_ids_from_context(context: Dict[str, Any], key: str) -> Optional[List[str]]:
    """Extract a list of non-empty string IDs from *context[key]*.

    Returns ``None`` if the key is absent or not a list, allowing callers
    to distinguish "not provided" from "empty list".
    """
    raw = context.get(key)
    if not isinstance(raw, list):
        return None
    return [str(item).strip() for item in raw if str(item).strip()]


def enabled_skill_ids_from_context(context: Dict[str, Any]) -> Optional[List[str]]:
    return _extract_ids_from_context(context, "enabled_skills")


def enabled_mcp_ids_from_context(context: Dict[str, Any]) -> Optional[List[str]]:
    return _extract_ids_from_context(context, "enabled_mcps")


def enabled_kb_ids_from_context(context: Dict[str, Any]) -> Optional[List[str]]:
    return _extract_ids_from_context(context, "enabled_kbs")


# ── Full resolution (static catalog + public DB capabilities + overrides) ───


def _merge_kind(
    base_items: list,
    user_overrides: list,
    *,
    market_unlock: bool = False,
) -> List[str]:
    """Merge base catalog items with user overrides, return sorted enabled IDs.

    Only IDs present in base_items are eligible; user_overrides can only
    flip the enabled flag for existing items, never resurrect deleted ones.

    **Admin lock rule**: if an item is disabled in the base catalog
    (catalog.json ``enabled=false``), user overrides CANNOT re-enable it —
    except, with ``market_unlock`` (connectors only), an override recorded by
    installing the item from the market (``overrides.market_installed``):
    admin-disabled organization connectors are offered there for users to install.
    """
    from core.capabilities.catalog.overrides import market_installed

    # Build base map: id -> enabled
    base_map: Dict[str, bool] = {}
    for item in base_items:
        if not isinstance(item, dict):
            continue
        item_id = str(item.get("id", "")).strip()
        if item_id:
            base_map[item_id] = bool(item.get("enabled", True))

    enabled_map = dict(base_map)
    for item in user_overrides:
        if isinstance(item, dict):
            item_id = str(item.get("id", "")).strip()
            # Only update existing IDs — do not re-add items deleted from catalog.
            # Admin-disabled items (base enabled=false) are locked — user cannot re-enable.
            if item_id and item_id in enabled_map and (
                base_map.get(item_id, True) or (market_unlock and market_installed(item))
            ):
                enabled_map[item_id] = bool(item.get("enabled", False))
    return sorted(k for k, v in enabled_map.items() if v)


def _owned_enabled_ids(
    db: Session,
    user_id: str,
    overrides: Dict[str, Any],
) -> Tuple[List[str], List[str]]:
    """The enabled ids among the user's **own private skills / MCPs** (owner_user_id == user_id).

    Private / skill-marketplace-installed capabilities are not in the global
    catalog (excluded by ``_private_skill_ids``), so ``_merge_kind`` (which only
    recognizes ids from the global base catalog) can never reach them — meaning
    a user's activated private skills / MCPs would not get injected into the
    agent toolbox and system prompt. This function fills that gap: it computes
    effective-enabled by "override first, otherwise AdminSkill.is_enabled" (same
    semantics as the /v1/catalog display and the PATCH that writes overrides),
    returning (owned_skill_ids, owned_mcp_ids).

    Multi-tenant safety: only rows with ``owner_user_id == user_id`` are taken,
    never leaking into another user.
    """
    from core.db.models import AdminMcpServer, AdminSkill

    def _ov_map(key: str) -> Dict[str, bool]:
        return {
            str(o["id"]).strip(): bool(o.get("enabled", False))
            for o in (overrides.get(key) or [])
            if isinstance(o, dict) and str(o.get("id", "")).strip()
        }

    def _collect(model, id_col, label: str, *, dep_gated: bool = False) -> List[str]:
        # Only fetch the (id, is_enabled) two columns — large fields like AdminSkill.skill_content / extra_files need not be hydrated.
        ov = _ov_map(label)
        out: List[str] = []
        try:
            q = db.query(id_col, model.is_enabled).filter(model.owner_user_id == user_id)
            if dep_gated:
                # Skills whose dependencies are not yet installed (dep_status='installing') are soft-disabled: not loaded at runtime, to avoid the script
                # erroring midway due to a missing package. It is still visible on the capability center / skills page marked "installing", and auto-recovers once installed.
                q = q.filter(model.dep_status == "ready")
            rows = q.all()
        except Exception as exc:  # noqa: BLE001
            logger.warning("owned %s resolve failed user=%s: %s", label, user_id, exc)
            return out
        for rid, is_enabled in rows:
            rid = str(rid or "").strip()
            if rid and ov.get(rid, bool(is_enabled)):
                out.append(rid)
        return out

    from core.harness.registry.execution_catalog import local_plugin_configs as configs

    owned_mcps = set(_collect(AdminMcpServer, AdminMcpServer.server_id, "mcps"))
    mcp_overrides = _ov_map("mcps")
    owned_mcps.update(sid for sid in configs(user_id) if mcp_overrides.get(sid, True))
    return (
        _collect(AdminSkill, AdminSkill.skill_id, "skills", dep_gated=True),
        sorted(owned_mcps),
    )


def resolve_explicit_runtime_capabilities(
    db: Session,
    user_id: str,
    *,
    skill_ids: Optional[List[str]] = None,
    mcp_ids: Optional[List[str]] = None,
) -> Tuple[List[str], List[str], List[str], List[str]]:
    """Resolve capabilities that may be summoned explicitly for one turn.

    An installed public or user-owned capability may be summoned even when its
    global or personal enabled switch is off. Missing installations, foreign
    private capabilities, and dependency-blocked skills remain unavailable.

    Returns ``(allowed_skills, allowed_mcps, unavailable_skills,
    unavailable_mcps)`` while preserving request order.
    """

    def _clean(raw: Optional[List[str]]) -> List[str]:
        return list(
            dict.fromkeys(
                str(item).strip()
                for item in (raw or [])
                if isinstance(item, str) and item.strip()
            )
        )

    requested_skills = _clean(skill_ids)
    requested_mcps = _clean(mcp_ids)
    if not requested_skills and not requested_mcps:
        return [], [], [], []

    # Explicit invocation is an opt-in for this turn. Installation and ownership
    # are the grants; enabled switches only govern ambient/default assembly.
    base_catalog = get_runtime_catalog(db, include_runtime_details=False)
    allowed_skill_ids = {
        str(item.get("id") or "").strip()
        for item in (base_catalog.get("skills") or [])
        if isinstance(item, dict)
    }
    allowed_mcp_ids = {
        str(item.get("id") or "").strip()
        for item in (base_catalog.get("mcp") or [])
        if isinstance(item, dict)
    }

    from core.db.models import AdminMcpServer, AdminSkill

    if requested_skills:
        for sid, owner, dep_status in (
            db.query(AdminSkill.skill_id, AdminSkill.owner_user_id, AdminSkill.dep_status)
            .filter(AdminSkill.skill_id.in_(requested_skills))
            .all()
        ):
            if owner in (None, user_id) and dep_status == "ready":
                allowed_skill_ids.add(sid)
            else:
                allowed_skill_ids.discard(sid)

    if requested_mcps:
        for mid, owner in (
            db.query(AdminMcpServer.server_id, AdminMcpServer.owner_user_id)
            .filter(AdminMcpServer.server_id.in_(requested_mcps))
            .all()
        ):
            if owner in (None, user_id):
                allowed_mcp_ids.add(mid)
            else:
                allowed_mcp_ids.discard(mid)

    from core.harness.registry.execution_catalog import local_plugin_configs as configs

    allowed_mcp_ids.update(configs(user_id))

    # A suspended marketplace installation is no longer an active grant.
    # Its admin row remains for recovery, so existence alone must not revive it.
    if requested_mcps:
        from core.harness.registry.marketplace_catalog import marketplace_catalog

        suspended_ids = marketplace_catalog().suspended_mcp_ids(db, requested_mcps)
        allowed_mcp_ids.difference_update(suspended_ids)

    from core.harness.registry.run_capabilities import has_run_capabilities
    if has_run_capabilities():
        from core.harness.registry.run_capabilities import resolve_explicit_ids
        allowed_skill_ids, allowed_mcp_ids = resolve_explicit_ids(
            user_id, allowed_skill_ids, allowed_mcp_ids, requested_skills
        )

    allowed_skills = [sid for sid in requested_skills if sid in allowed_skill_ids]
    allowed_mcps = [mid for mid in requested_mcps if mid in allowed_mcp_ids]
    unavailable_skills = [sid for sid in requested_skills if sid not in allowed_skill_ids]
    unavailable_mcps = [mid for mid in requested_mcps if mid not in allowed_mcp_ids]
    return allowed_skills, allowed_mcps, unavailable_skills, unavailable_mcps


def _apply_desktop_cloud_bridge(result, *, user_id=None):
    """双端桌面本机后端：把云端授权 MCP / 技能合并进 enabled 清单（含本机同名抑制）。

    这里是 enabled 能力解析的单一真源——主对话、定时任务、批量子代理、作业
    唤醒等全部装配路径共用，桥合并在此做一次即全链路生效。故意应用在缓存
    **之外**：manifest 有自己的刷新节奏，不随本缓存冻结。云端部署 / 纯本机
    模式下桥未激活，原样返回（零行为变化）。
    """
    skills, agents, mcps = result
    try:
        from core.harness.registry.execution_catalog import apply_to_enabled_mcp_ids, apply_to_enabled_skill_ids

        bridged_mcps = apply_to_enabled_mcp_ids(list(mcps)) if mcps is not None else None
        bridged_skills = apply_to_enabled_skill_ids(list(skills)) if skills is not None else None
    except Exception:  # noqa: BLE001 - 保留本机默认值，再独立检查本机可用性
        bridged_skills, _, bridged_mcps = result
    from core.harness.registry.run_capabilities import has_run_capabilities
    if has_run_capabilities() and bridged_skills is not None:
        from core.harness.registry.run_capabilities import filter_available_names
        bridged_skills = filter_available_names(bridged_skills, user_id=user_id)
    return (bridged_skills, agents, bridged_mcps)


def resolve_all_runtime_enabled(
    db: Session,
    user_id: str,
) -> Tuple[Optional[List[str]], Optional[List[str]], Optional[List[str]]]:
    """Resolve user-effective enabled skills, agents, and MCPs in one pass.

    The merge is cached per user_id for 30 seconds. Each worker has its own
    cache, so a hit also requires the user's overrides and the shared capability
    revision to be unchanged: a toggle saved by another worker applies at once.

    Loads static catalog + public DB capabilities and ``CatalogService`` once,
    then merges base defaults with per-user overrides.

    Returns ``(enabled_skills, enabled_agents, enabled_mcps)``.
    On error, returns ``(None, None, None)`` so callers fall back to
    static catalog defaults.
    """
    now = monotonic()
    try:
        # Lazy import to avoid circular dependency at module level
        from core.capabilities.catalog.overrides import CatalogService
        from core.db.capability_revision import current_revision

        overrides = CatalogService(db).get_user_overrides(user_id)
        stamp = (current_revision(), overrides)
        with process_state().capability_cache_lock:
            cached = process_state().capability_cache.get(user_id)
        if cached is not None:
            expires_at, cached_stamp, result = cached
            if now < expires_at and cached_stamp == stamp:
                return _apply_desktop_cloud_bridge(result, user_id=user_id)

        base_catalog = get_runtime_catalog(db, include_runtime_details=False)

        skills = _merge_kind(
            base_catalog.get("skills") or [],
            overrides.get("skills", []),
        )
        agents = _merge_kind(
            base_catalog.get("agents") or [],
            overrides.get("agents", []),
        )
        mcps = _merge_kind(
            base_catalog.get("mcp") or [],
            overrides.get("mcps", []),
            market_unlock=True,
        )
        # Merge in the user's own activated private / skill-marketplace-installed skills / MCPs (not in the
        # global catalog, unreachable by _merge_kind) — so each user's agent toolbox / system prompt varies by their activated capabilities.
        owned_skills, owned_mcps = _owned_enabled_ids(db, user_id, overrides)
        # Dedup: if a privately-installed skill / MCP has already been set global by an admin (same underlying entry_name), drop the private
        # copy — otherwise the same capability would be loaded twice (global id=entry, private id=entry-fingerprint), which is wasteful and also lets
        # the model see two identically-named, identical-content tools/skills. Same semantics as the dedup on the /v1/catalog display side.
        from core.capabilities.skills.installation import base_entry_name

        if owned_skills:
            _global_skills = set(skills)
            owned_skills = [
                sid for sid in owned_skills if base_entry_name(sid, user_id) not in _global_skills
            ]
            if owned_skills:
                skills = sorted(_global_skills | set(owned_skills))
        if owned_mcps:
            _global_mcps = set(mcps)
            owned_mcps = [
                mid for mid in owned_mcps if base_entry_name(mid, user_id) not in _global_mcps
            ]
            if owned_mcps:
                mcps = sorted(_global_mcps | set(owned_mcps))
        result = (skills, agents, mcps)

        # Store in cache
        with process_state().capability_cache_lock:
            process_state().capability_cache[user_id] = (now + _CAPABILITY_CACHE_TTL, stamp, result)

        return _apply_desktop_cloud_bridge(result, user_id=user_id)
    except Exception as exc:
        logger.warning("resolve_all_runtime_enabled failed: %s (user=%s)", exc, user_id)
        return None, None, None


def invalidate_capability_cache(user_id: Optional[str] = None) -> None:
    """Invalidate capability cache. Pass user_id to clear a specific user, or None for all."""
    with process_state().capability_cache_lock:
        if user_id is None:
            process_state().capability_cache.clear()
        else:
            process_state().capability_cache.pop(user_id, None)


def invalidate_after_override(user_id: str) -> None:
    """Make a changed catalog override take effect on the user's next message
    (the system prompt and the 30s capability cache would otherwise hide it)."""
    try:
        from prompts.prompt_runtime import invalidate_prompt_cache

        invalidate_prompt_cache()
    except Exception:  # noqa: BLE001 - the prompt cache also expires on its own
        pass
    invalidate_capability_cache(str(user_id))


@dataclass
class ResolverState:
    capability_cache_lock: object = field(default_factory=lambda: Lock())
    capability_cache: Dict[str, Tuple[float, tuple, Tuple[Optional[List[str]], Optional[List[str]], Optional[List[str]]]]] = field(default_factory=lambda: {})


_STATE = ResolverState()



def process_state() -> ResolverState:
    return _STATE
