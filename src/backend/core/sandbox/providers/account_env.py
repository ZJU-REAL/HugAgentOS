"""Account configuration passed to backend tools and sandbox commands."""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def _firecrawl_extra_envs() -> dict[str, str]:
    """Deployment-level credentials for the preinstalled firecrawl CLI, which reads env vars.

    The admin system config (``firecrawl.api_key`` / ``firecrawl.api_url``) is the only
    source; there is no .env fallback. The CLI skips cloud auth when it sees an api_url, and
    a self-hosted instance may need both. With neither set, firecrawl commands fail
    unauthenticated and point the user to the admin console.
    """
    try:
        from core.config.store.system_config import SystemConfigService

        svc = SystemConfigService.get_instance()
        api_key = (svc.get("firecrawl.api_key") or "").strip()
        api_url = (svc.get("firecrawl.api_url") or "").strip()
    except Exception as exc:  # noqa: BLE001
        logger.warning("[firecrawl] read firecrawl config failed: %s", exc)
        return {}
    out: dict[str, str] = {}
    if api_key:
        out["FIRECRAWL_API_KEY"] = api_key
    if api_url:
        out["FIRECRAWL_API_URL"] = api_url
    return out
