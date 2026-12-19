"""Shared per-user OpenSandbox credential bind-mount builder."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Callable, Optional, Sequence, Tuple

from core.sandbox.workspace.identity import safe_user_id

logger = logging.getLogger(__name__)

_SANDBOX_HOME = "/home/ubuntu"


def build_creds_mounts(
    *,
    user_id: Optional[str],
    settings_obj: Any,
    enabled_attr: str,
    cache_name: str,
    cache_dir_fn: Callable[[str], Path],
    subpaths: Sequence[Tuple[str, str]],
    volume_prefix: str,
    log_label: str,
) -> list[Any]:
    """Build per-user read-write OpenSandbox Volume bind-mounts for CLI credentials."""
    if not getattr(settings_obj.sandbox, enabled_attr):
        return []
    uid = safe_user_id(user_id or "")
    if not uid:
        return []
    host_storage = (settings_obj.sandbox.opensandbox_host_storage_path or "").strip().rstrip("/")
    if not host_storage:
        logger.warning(
            "[opensandbox] %s creds bind mount enabled but HOST_STORAGE_PATH "
            "not configured; %s will have no persisted credentials",
            log_label,
            log_label,
        )
        return []
    cache_dir = cache_dir_fn(uid)
    try:
        for sub, _mount in subpaths:
            (cache_dir / sub).mkdir(parents=True, exist_ok=True)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "[opensandbox] failed to pre-create %s dir %s: %s; "
            "skipping %s creds bind mount",
            cache_name,
            cache_dir,
            exc,
            log_label,
        )
        return []
    try:
        from opensandbox.models.sandboxes import Host, Volume
    except ImportError:
        return []
    slug = re.sub(r"[^a-z0-9-]", "-", uid.lower()).strip("-") or "u"
    out: list[Any] = []
    for idx, (sub, mount_path) in enumerate(subpaths):
        vol_name = f"{volume_prefix}{idx}-{slug}"[:63].rstrip("-") or f"{volume_prefix}{idx}"
        out.append(
            Volume(
                name=vol_name,
                host=Host(path=f"{host_storage}/{cache_name}/{uid}/{sub}"),
                mount_path=mount_path,
                read_only=False,
            )
        )
    return out
