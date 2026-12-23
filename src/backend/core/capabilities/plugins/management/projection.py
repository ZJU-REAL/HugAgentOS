"""Project plugin changes into the desktop store and refresh dependent caches."""

from __future__ import annotations

import logging
from typing import Any, Dict, Iterable, Optional

from core.capabilities.catalog.resolver import invalidate_capability_cache

logger = logging.getLogger(__name__)


def _desktop_store() -> Any:
    """The device's publication service, or None where runs carry no local capabilities."""
    from core.harness.registry.run_capabilities import has_run_capabilities

    if not has_run_capabilities():
        return None
    from core.harness.registry.local_publication import local_publication

    return local_publication()


def _project_plugin_to_store(definition: Dict[str, Any], *, owner_user_id: Optional[str]) -> None:
    """Desktop store: keep ``R/plugins/local/<slug>/`` and the component edges in step."""
    if (store := _desktop_store()) is not None:
        store.publish_local_plugin(definition, owner_user_id=owner_user_id)


def _remove_plugin_from_store(slug: str) -> None:
    if (store := _desktop_store()) is not None:
        store.remove_local_plugin(slug)


def refresh_after_change(owner_user_id: Optional[str], deleted_skills: Iterable[str] = ()) -> None:
    """Invalidate related caches after install/uninstall: skill cache + capability-resolution cache + MCP config cache.

    ``deleted_skills`` are skills the committed change removed; their local copies
    are dropped so they stop showing up under /workspace/skills/.
    """
    from core.capabilities.skills.store import write as skill_store

    skill_store.changed(deleted=deleted_skills)  # never raises
    try:
        invalidate_capability_cache(
            owner_user_id
        )  # None (a global plugin) clears every user's entry
    except Exception as exc:  # noqa: BLE001
        logger.debug("invalidate_capability_cache failed: %s", exc)
    try:
        from core.capabilities.mcp.service import McpServerConfigService

        McpServerConfigService.get_instance().invalidate_cache()
    except Exception as exc:  # noqa: BLE001
        logger.debug("mcp cache invalidate failed: %s", exc)
