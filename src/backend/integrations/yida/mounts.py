"""Per-user OpenSandbox credential mounts."""

from __future__ import annotations

from typing import Any, Optional

from core.foundation.config.settings import settings
from integrations.cli_connection.mounts import build_creds_mounts
from integrations.yida import storage as yida_storage
from integrations.yida.constants import YIDA_WORKSPACE_MOUNT

_YIDA_CREDS_SUBPATHS: tuple[tuple[str, str], ...] = (
    ("workspace", YIDA_WORKSPACE_MOUNT),
)


def mounts(user_id: Optional[str]) -> list[Any]:
    """Build the read-write bind-mount Volume for openyida login-state persistence (one per user)."""
    return build_creds_mounts(
        user_id=user_id,
        settings_obj=settings,
        enabled_attr="yida_creds_bind_mount_enabled",
        cache_name="yida_cache",
        cache_dir_fn=lambda uid: yida_storage.yida_cache_dir(uid),
        subpaths=_YIDA_CREDS_SUBPATHS,
        volume_prefix="yida",
        log_label="yida",
    )
