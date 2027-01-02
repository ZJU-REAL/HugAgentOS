"""Per-user OpenSandbox credential mounts."""

from __future__ import annotations

from typing import Any, Optional

from core.foundation.config.settings import settings
from integrations.cli_connection.mounts import build_creds_mounts
from integrations.dingtalk import storage as dws_storage

_DWS_HOME = "/home/ubuntu"
_DWS_CREDS_SUBPATHS: tuple[tuple[str, str], ...] = (
    ("home/.dws", f"{_DWS_HOME}/.dws"),
    ("home/.local/share/dws-cli", f"{_DWS_HOME}/.local/share/dws-cli"),
)


def mounts(user_id: Optional[str]) -> list[Any]:
    """Build the two read-write bind-mount Volumes for dws credential persistence (one set per user)."""
    return build_creds_mounts(
        user_id=user_id,
        settings_obj=settings,
        enabled_attr="dws_creds_bind_mount_enabled",
        cache_name="dws_cache",
        cache_dir_fn=lambda uid: dws_storage.dws_cache_dir(uid),
        subpaths=_DWS_CREDS_SUBPATHS,
        volume_prefix="dws",
        log_label="dws",
    )
