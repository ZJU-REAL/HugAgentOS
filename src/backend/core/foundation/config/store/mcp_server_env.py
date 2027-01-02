"""DB-backed env lookup for MCP servers running in the streamable-http container.

The MCP container's ``os.environ`` is frozen at ``docker-compose up`` time,
so admin-panel changes never reach it. ``get_runtime_value`` re-routes the
existing ``os.getenv`` idiom through ``SystemConfigService`` /
``ModelConfigService`` (both DB-cached for 30s) before falling back to env.
"""

from __future__ import annotations

import logging
import os
from typing import Optional

from core.foundation.config.constants import ENV_TO_CONFIG_KEY
from core.foundation.config.store import system_config

logger = logging.getLogger(__name__)


# Env vars produced by ``core.models.mcp_env.mcp_env_overlay()``. Looking up
# a non-model env var should not pay the cost of building that dict.
_MODEL_CONFIG_ENV_VARS: frozenset[str] = frozenset({
    "MODEL_URL", "API_KEY", "BASE_MODEL_NAME",
    "OPENAI_API_BASE", "OPENAI_BASE_URL", "OPENAI_API_KEY",
    "MEM0_EMBED_URL", "MEM0_EMBED_MODEL", "MEM0_EMBED_API_KEY", "MEM0_EMBED_DIMS",
    "RERANKER_URL", "RERANKER_MODEL", "RERANKER_API_KEY",
})


def get_runtime_value(env_var: str, default: Optional[str] = None) -> Optional[str]:
    """Resolve an env-var name against admin DB configs first, then env."""
    try:
        config_key = ENV_TO_CONFIG_KEY.get(env_var)
        if config_key:
            val = system_config.SystemConfigService.get_instance().get(config_key)
            if val:
                return val
    except Exception as exc:
        logger.debug("[runtime_env] system_config lookup failed for %s: %s", env_var, exc)

    if env_var in _MODEL_CONFIG_ENV_VARS:
        try:
            from core.foundation.harness.registry.core_services import model_environment

            val = model_environment().get(env_var)
            if val:
                return val
        except Exception as exc:
            logger.debug("[runtime_env] model_config lookup failed for %s: %s", env_var, exc)

    return os.getenv(env_var, default)
