"""Desktop local-mode gate (edition-agnostic).

``local_mode_enabled()`` is the single guard for every desktop local capability (local
folder projects, folder grants, the execution policy gate). It is True only under
``DEPLOY_PROFILE=local``, so compose / cloud / web deployments never expose them.
"""

from __future__ import annotations

from core.foundation.config import settings as app_config


def local_mode_enabled() -> bool:
    try:
        return bool(app_config.settings.deploy.is_local)
    except Exception:
        return False


def install_local_network_tuning() -> bool:
    """Local profile only: keep a slow desktop resolver off the message path.

    A cloud deployment resolves through a datacenter cache and must keep seeing
    live answers, so the DNS cache is installed here and nowhere else. Safe to
    call repeatedly — the first call is the one that takes effect.
    """
    if not local_mode_enabled():
        return False
    from core.foundation.infra.network.dns_cache import install

    return install()


__all__ = ["local_mode_enabled", "install_local_network_tuning"]
