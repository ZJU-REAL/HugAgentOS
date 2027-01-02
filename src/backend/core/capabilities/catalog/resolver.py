"""What one user's run may use: the shared catalog, their own switches and private items."""

from __future__ import annotations

import logging
from time import monotonic
from typing import Any, Dict, List, Optional, Tuple

from core.capabilities.catalog.overrides import CatalogService, market_installed
from core.capabilities.catalog.public_catalog import shared_runtime_catalog
from core.capabilities.skills.installation import base_entry_name
from core.foundation.db.models import AdminMcpServer, AdminSkill
from core.foundation.db.revisions import capability_revision
from core.foundation.harness.constants import MCP_CHANGED
from core.foundation.harness.registry import run_capabilities
from core.foundation.harness.registry.cache_invalidation import cache_invalidators
from core.foundation.harness.registry.device_catalog import (
    apply_to_enabled_mcp_ids,
    apply_to_enabled_skill_ids,
    bridge_context,
    local_plugin_configs,
)
from core.foundation.harness.registry.packages import marketplace_catalog
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)
_CAPABILITY_CACHE_TTL = 30.0

# (skill ids, agent ids, connector ids); None when they could not be resolved.
EnabledIds = Tuple[Optional[List[str]], Optional[List[str]], Optional[List[str]]]
# {user id: (expires at, (revision, the user's overrides), enabled ids)}
_capability_cache: Dict[str, Tuple[float, tuple, EnabledIds]] = {}


def enabled_ids_from_context(context: Dict[str, Any], key: str) -> Optional[List[str]]:
    """The ids a run's context names under ``key``; None when it leaves them to the catalog."""
    raw = context.get(key)
    if not isinstance(raw, list):
        return None
    return [str(item).strip() for item in raw if str(item).strip()]


def _merge_kind(
    base_items: list, user_overrides: list, *, market_unlock: bool = False
) -> List[str]:
    """Ids of ``base_items`` left on by the user. An override reaches an item the administrator
    switched off only with ``market_unlock``, for one the user installed from the market."""
    enabled_map = {item["id"]: bool(item.get("enabled", True)) for item in base_items}
    enabled = {iid for iid, on in enabled_map.items() if on}
    for item in user_overrides:
        iid = item["id"]
        if enabled_map.get(iid) or (
            iid in enabled_map and market_unlock and market_installed(item)
        ):
            (enabled.add if item["enabled"] else enabled.discard)(iid)
    return sorted(enabled)


def _owned_enabled_ids(
    db: Session, user_id: str, overrides: Dict[str, Any]
) -> Tuple[List[str], List[str]]:
    """The user's private skills and connectors that are on, as ``(skill ids, connector ids)``."""
    switched = {
        kind: {item["id"]: bool(item["enabled"]) for item in overrides.get(kind) or []}
        for kind in ("skills", "mcps")
    }

    def collect(kind: str, model, id_col, *conditions) -> List[str]:
        try:
            rows = (
                db.query(id_col, model.is_enabled)
                .filter(model.owner_user_id == user_id, *conditions)
                .all()
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("owned %s resolve failed user=%s: %s", kind, user_id, exc)
            return []
        return [item_id for item_id, on in rows if switched[kind].get(item_id, bool(on))]

    mcps = set(collect("mcps", AdminMcpServer, AdminMcpServer.server_id))
    mcps.update(sid for sid in local_plugin_configs(user_id) if switched["mcps"].get(sid, True))
    skills = collect("skills", AdminSkill, AdminSkill.skill_id, AdminSkill.dep_status == "ready")
    return skills, sorted(mcps)


def resolve_explicit_runtime_capabilities(
    db: Session,
    user_id: str,
    *,
    skill_ids: Optional[List[str]] = None,
    mcp_ids: Optional[List[str]] = None,
) -> Tuple[List[str], List[str], List[str], List[str]]:
    """Check what a request names: ``(skills, connectors, refused skills, refused connectors)``.

    A capability the user switched off may still be named; one they cannot see may not.
    """

    def clean(raw: Optional[List[str]]) -> List[str]:
        return list(
            dict.fromkeys(i.strip() for i in (raw or []) if isinstance(i, str) and i.strip())
        )

    requested_skills, requested_mcps = clean(skill_ids), clean(mcp_ids)
    if not requested_skills and not requested_mcps:
        return [], [], [], []

    catalog = shared_runtime_catalog(db, include_runtime_details=False)
    allowed_skill_ids = {item["id"] for item in catalog["skills"]}
    allowed_mcp_ids = {item["id"] for item in catalog["mcp"]}

    # A row decides over the catalog item of the same id.
    if requested_skills:
        rows = (
            db.query(AdminSkill.skill_id, AdminSkill.owner_user_id, AdminSkill.dep_status)
            .filter(AdminSkill.skill_id.in_(requested_skills))
            .all()
        )
        allowed_skill_ids -= {row.skill_id for row in rows}
        allowed_skill_ids |= {
            row.skill_id
            for row in rows
            if row.owner_user_id in (None, user_id) and row.dep_status == "ready"
        }
    if requested_mcps:
        rows = (
            db.query(AdminMcpServer.server_id, AdminMcpServer.owner_user_id)
            .filter(AdminMcpServer.server_id.in_(requested_mcps))
            .all()
        )
        allowed_mcp_ids -= {row.server_id for row in rows}
        allowed_mcp_ids |= {row.server_id for row in rows if row.owner_user_id in (None, user_id)}

    allowed_mcp_ids.update(local_plugin_configs(user_id))
    if requested_mcps:
        allowed_mcp_ids.difference_update(
            marketplace_catalog().suspended_mcp_ids(db, requested_mcps)
        )
    if run_capabilities.has_run_capabilities():
        allowed_skill_ids, allowed_mcp_ids = run_capabilities.resolve_explicit_ids(
            user_id, allowed_skill_ids, allowed_mcp_ids, requested_skills
        )

    return (
        [s for s in requested_skills if s in allowed_skill_ids],
        [m for m in requested_mcps if m in allowed_mcp_ids],
        [s for s in requested_skills if s not in allowed_skill_ids],
        [m for m in requested_mcps if m not in allowed_mcp_ids],
    )


def _apply_desktop_cloud_bridge(result: EnabledIds, user_id: str) -> EnabledIds:
    """Add what a desktop synced from its cloud account; elsewhere, a copy of the cached ids."""
    skills, agents, mcps = result
    on_desktop = run_capabilities.has_run_capabilities()
    try:
        bridged_mcps = list(mcps)
        # Off the desktop the bridge has no connector to add, but looks for some with five queries.
        if on_desktop or bridge_context() is not None:
            bridged_mcps = apply_to_enabled_mcp_ids(bridged_mcps)
        bridged_skills = apply_to_enabled_skill_ids(list(skills))
    except Exception:  # noqa: BLE001
        bridged_skills, bridged_mcps = skills, mcps
    if on_desktop:
        bridged_skills = run_capabilities.filter_available_names(bridged_skills, user_id=user_id)
    return bridged_skills, agents, bridged_mcps


def _merge_owned(global_ids: List[str], owned_ids: List[str], user_id: str) -> List[str]:
    if not owned_ids:
        return global_ids

    global_set = set(global_ids)
    extra = [cid for cid in owned_ids if base_entry_name(cid, user_id) not in global_set]
    return sorted(global_set | set(extra)) if extra else global_ids


def resolve_all_runtime_enabled(db: Session, user_id: str) -> EnabledIds:
    """The skills, sub-agents and connectors a user has on; every chat turn asks.

    Costs the query for the user's overrides while nothing changed.
    """
    now = monotonic()
    try:
        overrides = CatalogService(db).get_user_overrides(user_id)
        stamp = (capability_revision.current_revision(), overrides)
        cached = _capability_cache.get(user_id)
        if cached is None or now >= cached[0] or cached[1] != stamp:
            catalog = shared_runtime_catalog(db, include_runtime_details=False)
            skills = _merge_kind(catalog["skills"], overrides["skills"])
            agents = _merge_kind(catalog["agents"], overrides["agents"])
            mcps = _merge_kind(catalog["mcp"], overrides["mcps"], market_unlock=True)
            owned_skills, owned_mcps = _owned_enabled_ids(db, user_id, overrides)
            cached = (
                now + _CAPABILITY_CACHE_TTL,
                stamp,
                (
                    _merge_owned(skills, owned_skills, user_id),
                    agents,
                    _merge_owned(mcps, owned_mcps, user_id),
                ),
            )
            _capability_cache[user_id] = cached
        return _apply_desktop_cloud_bridge(cached[2], user_id)
    except Exception as exc:
        logger.warning("resolve_all_runtime_enabled failed: %s (user=%s)", exc, user_id)
        return None, None, None


def invalidate_capability_cache(user_id: Optional[str] = None) -> None:
    if user_id is None:
        _capability_cache.clear()
    else:
        _capability_cache.pop(user_id, None)


cache_invalidators().register(MCP_CHANGED, "capability_resolution", invalidate_capability_cache)


def invalidate_after_override(user_id: str) -> None:
    try:
        from prompts.prompt_runtime import invalidate_prompt_cache

        invalidate_prompt_cache()
    except Exception:  # noqa: BLE001
        pass
    invalidate_capability_cache(str(user_id))
