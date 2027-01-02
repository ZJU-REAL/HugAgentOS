"""The one place that invalidates every cache a skill change affects."""

from __future__ import annotations

import logging

from core.capabilities.catalog.loader import invalidate_catalog_cache, load_catalog
from core.capabilities.catalog.public_catalog import invalidate_runtime_catalog_cache
from core.capabilities.catalog.resolver import invalidate_capability_cache
from core.capabilities.skills.loading import loader_factory
from core.foundation.harness.registry.cache_invalidation import cache_invalidators
from core.foundation.infra.failures import record_best_effort_failure

logger = logging.getLogger(__name__)


def refresh_skill_caches() -> None:
    cache_invalidators().run("before_skill_refresh")
    loader_factory.get_skill_loader(reset=True)
    invalidate_catalog_cache()

    for refresh in (
        invalidate_capability_cache,
        invalidate_runtime_catalog_cache,
        lambda: cache_invalidators().run("after_skill_refresh"),
    ):
        try:
            refresh()
        except Exception as exc:
            record_best_effort_failure(
                "core.capabilities.skills.cache_refresh:refresh_skill_caches", exc
            )

    try:
        load_catalog(include_runtime_details=False)
    except Exception as exc:
        logger.warning("Failed to eagerly refresh catalog cache after skill mutation: %s", exc)


def refresh_after_commit() -> None:
    """Refresh without turning a mutation that is already committed into an HTTP 500."""
    try:
        refresh_skill_caches()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Skill cache refresh failed after a committed mutation: %s", exc)
