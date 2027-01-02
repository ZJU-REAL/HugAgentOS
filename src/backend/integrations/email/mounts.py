"""Per-user OpenSandbox credential mounts."""

from __future__ import annotations

from typing import Any, Optional

from core.foundation.config.settings import settings
from integrations.cli_connection.mounts import build_creds_mounts
from integrations.email import storage as email_storage

_EMAIL_HOME = "/home/ubuntu"
_EMAIL_CREDS_SUBPATHS: tuple[tuple[str, str], ...] = (
    ("home/.config/himalaya", f"{_EMAIL_HOME}/.config/himalaya"),
)


def mounts(user_id: Optional[str]) -> list[Any]:
    """Build the read-write bind-mount Volume for himalaya credential persistence (one per user)."""
    return build_creds_mounts(
        user_id=user_id,
        settings_obj=settings,
        enabled_attr="email_creds_bind_mount_enabled",
        cache_name="email_cache",
        cache_dir_fn=lambda uid: email_storage.email_cache_dir(uid),
        subpaths=_EMAIL_CREDS_SUBPATHS,
        volume_prefix="email",
        log_label="email",
    )
