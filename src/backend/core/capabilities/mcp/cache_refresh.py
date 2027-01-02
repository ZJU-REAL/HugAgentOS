"""Drop what this process derived from the MCP server rows, after a committed change.

Each module that caches such data registers its own clearing function when it is
imported, under ``MCP_CHANGED``: a module that was never imported has nothing to clear.
Other processes follow the capability revision.
"""

from __future__ import annotations

import logging

from core.foundation.harness.constants import MCP_CHANGED
from core.foundation.harness.registry.cache_invalidation import cache_invalidators

logger = logging.getLogger(__name__)


def _log_failure(name: str, exc: Exception) -> None:
    logger.warning("MCP cache invalidation failed: %s: %s", name, exc)


def refresh_mcp_caches() -> None:
    cache_invalidators().run(MCP_CHANGED, on_error=_log_failure)
