"""Shared per-user CLI credential cache path, env isolation, and purge helpers."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Callable, Dict, Iterable, Mapping, Optional

from core.foundation.config.settings import settings

logger = logging.getLogger(__name__)


def cli_cache_dir(cache_name: str, user_id: str) -> Path:
    return settings.storage.root / cache_name / user_id


def cli_home_dir(cache_dir: Path) -> Path:
    return cache_dir / "home"


def build_isolated_home_env(
    home: Path,
    *,
    extra_envs: Optional[Mapping[str, str]] = None,
    strip_keys: Iterable[str] = (),
    log_tag: str = "cli",
) -> Dict[str, str]:
    """Build a subprocess environment pinned to a per-user isolated ``HOME``."""
    try:
        home.mkdir(parents=True, exist_ok=True)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[%s] mkdir home %s failed: %s", log_tag, home, exc)
    env = dict(os.environ)
    env["HOME"] = str(home)
    if extra_envs:
        env.update(extra_envs)
    for key in strip_keys:
        env.pop(key, None)
    return env


def purge_user_cache(
    cache_dir_fn: Callable[[str], Path],
    user_id: str,
    *,
    log_tag: str,
) -> None:
    """Empty a user's credential cache directory in place (preserving bind-mount sources)."""
    from core.workspace.sandbox.credentials import purge_credential_dir
    from core.workspace.sandbox.path_rules.paths import safe_user_id

    if not safe_user_id(user_id):
        return
    try:
        purge_credential_dir(cache_dir_fn(user_id))
    except Exception as exc:  # noqa: BLE001
        logger.warning("[%s] cache purge failed user=%s: %s", log_tag, user_id, exc)
