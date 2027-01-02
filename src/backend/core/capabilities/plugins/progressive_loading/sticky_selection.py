"""Bring back, on each later turn, the plugins that a chat has already loaded."""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, Iterable, List, Optional

from core.capabilities.catalog import resolver
from core.capabilities.plugins.packaging.sources import component_keys
from core.capabilities.plugins.progressive_loading.activation_history import (
    load_activated_plugin_slugs,
)
from core.capabilities.plugins.progressive_loading.cloud_selection import cloud_sticky_selection
from core.capabilities.plugins.progressive_loading.models import (
    StickyPluginCapabilities,
    visible_installations,
)
from core.foundation.db import engine
from core.foundation.harness.capability_errors import CapabilityError
from core.foundation.harness.registry import run_capabilities

logger = logging.getLogger(__name__)


def _unique(*groups: Iterable[str]) -> List[str]:
    return list(dict.fromkeys(item for group in groups for item in group))


def _restore_cloud(result: StickyPluginCapabilities, tokens: List[str], user_id: str) -> None:
    """Plugins of the signed-in cloud account, from the device's copy of them.

    Legacy unscoped tokens remain local-only. New cloud activations are saved
    with their canonical profile so an account switch cannot retarget a slug.
    """
    rows = cloud_sticky_selection(tokens, user_id=user_id, unavailable_out=result.unavailable_ids)
    for row in rows:
        try:
            skill_ids, mcp_ids = run_capabilities.cloud_binding_ids(
                [row.install_id], user_id=user_id
            )
        except (CapabilityError, OSError, ValueError):
            result.unavailable_ids.append(row.install_id)
            continue
        result.install_ids.append(row.install_id)
        result.slugs.append(row.key)
        result.skill_ids.extend(skill_ids)
        result.mcp_ids.extend(mcp_ids)


def _selected(rows: List[Any], tokens: List[str], user_id: str) -> Dict[str, Any]:
    """``{install id: installation}`` the saved tokens name, in their order."""
    by_id = {str(row.install_id): row for row in rows}
    by_slug: Dict[str, List[Any]] = {}
    for row in rows:
        by_slug.setdefault(str(row.slug), []).append(row)
    selected: Dict[str, Any] = {}
    for token in tokens:
        row = by_id.get(token)
        if row is None:
            # Legacy activation rows stored only the slug. Prefer the user's own
            # installation when a private/global duplicate exists, matching
            # catalog visibility semantics.
            row = min(
                by_slug.get(token) or [],
                key=lambda item: (item.owner_user_id != user_id, str(item.install_id)),
                default=None,
            )
        if row is not None:
            selected.setdefault(str(row.install_id), row)
    return selected


def resolve_sticky_plugin_capabilities(
    *,
    user_id: str,
    chat_id: Optional[str],
    load_extra_data: Optional[Callable[[], Dict[str, Any]]] = None,
    load_installations: Optional[Callable[[], List[Any]]] = None,
) -> StickyPluginCapabilities:
    """Resolve durable plugin activations before normal capability narrowing.

    Personal catalog switches intentionally do not participate: once the user
    explicitly loads a plugin in a chat, its components remain expanded for
    that chat. Every turn still revalidates the installation's visibility and
    each component's admin/global state, dependency readiness and ownership;
    uninstalling or administratively disabling a component therefore removes
    it immediately.

    ``load_extra_data`` and ``load_installations`` hand in the turn's own reads
    of the chat row and of the user's visible installations (see
    :func:`~core.capabilities.plugins.progressive_loading.models.load_visible_installations`);
    without them they are read here.
    """
    tokens = load_activated_plugin_slugs(chat_id, load_extra_data)
    result = StickyPluginCapabilities()
    if not tokens or not user_id:
        return result
    _restore_cloud(result, tokens, user_id)

    try:
        with engine.SessionLocal() as db:
            rows = (
                load_installations() if load_installations else visible_installations(db, user_id)
            )
            selected = _selected(rows, tokens, user_id)
            components = [row.component_ids or {} for row in selected.values()]
            skills, mcps, unavailable_skills, unavailable_mcps = (
                resolver.resolve_explicit_runtime_capabilities(
                    db,
                    user_id,
                    skill_ids=_unique(*(component_keys(item, "skills") for item in components)),
                    mcp_ids=_unique(*(component_keys(item, "mcp") for item in components)),
                )
            )
            result.install_ids = _unique(result.install_ids, selected)
            result.slugs = _unique(result.slugs, (str(row.slug) for row in selected.values()))
            result.skill_ids = _unique(result.skill_ids, skills)
            result.mcp_ids = _unique(result.mcp_ids, mcps)
            if unavailable_skills or unavailable_mcps:
                logger.info(
                    "[plugin-loader] sticky activation partially unavailable "
                    "chat=%s installs=%s skipped_skills=%s skipped_mcps=%s",
                    chat_id,
                    result.install_ids,
                    unavailable_skills,
                    unavailable_mcps,
                )
    except Exception as exc:  # noqa: BLE001
        logger.warning("[plugin-loader] sticky capability resolve failed: %s", exc)
    return result
