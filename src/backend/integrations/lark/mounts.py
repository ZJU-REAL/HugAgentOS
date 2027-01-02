"""Per-user OpenSandbox credential mounts."""

from __future__ import annotations

from typing import Any, Optional

from core.foundation.config.settings import settings
from integrations.cli_connection.mounts import build_creds_mounts
from integrations.lark import storage as lark_storage

_LARK_HOME = "/home/ubuntu"
_LARK_CREDS_SUBPATHS: tuple[tuple[str, str], ...] = (
    ("home/.lark-cli", f"{_LARK_HOME}/.lark-cli"),
    ("home/.local/share/lark-cli", f"{_LARK_HOME}/.local/share/lark-cli"),
)


def mounts(user_id: Optional[str]) -> list[Any]:
    """Build the two read-write bind-mount Volumes for lark-cli credential persistence (one set per user)."""
    return build_creds_mounts(
        user_id=user_id,
        settings_obj=settings,
        enabled_attr="lark_creds_bind_mount_enabled",
        cache_name="lark_cache",
        cache_dir_fn=lambda uid: lark_storage.lark_cache_dir(uid),
        subpaths=_LARK_CREDS_SUBPATHS,
        volume_prefix="lark",
        log_label="lark",
    )
